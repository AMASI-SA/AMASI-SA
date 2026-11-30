"""Owner-only Mezan V2 dashboard backed by V2 operational sources.

The response intentionally preserves the legacy dashboard contract so the same
UI can be reused. Orders/sales come from ``unified_orders``; product costs are
resolved from approved supplier invoice components for received units and current
catalog costs for uncovered units; bundle and approved correction authority is
preserved. Ad spend comes from the native V2 reporting
facts (with Google kept as an explicitly labelled transitional read). Salaries, shipping configuration and
payment fee formulae stay inherited from the legacy dashboard response.
"""
from __future__ import annotations
from product_traffic_sources import load_product_traffic_sources, resolve_traffic_source, add_traffic_units, traffic_sources

import asyncio
import functools
import latency_evidence
from copy import deepcopy
from dashboard_cpu_budget import CPUWorkBudget, COST_PROFIT_BUDGET_MS, PARSER_BUDGET_MS
from dashboard_snapshot_cache import DashboardSnapshotBusy, DashboardSnapshotCache, DashboardSnapshotTimeout
import logging
import re
import unicodedata
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from auth import ensure_user_settings
from awaiting_payment_cohort import READER_VERSION as FINANCIAL_COHORT_READER_VERSION, split_financial_cohort
from awaiting_payment_eligibility import (
    AWAITING_PAYMENT_RAW_PROJECTION, ELIGIBILITY_FIELD, attach_financial_cohort_eligibility,
    financial_cohort_eligibility,
)
from awaiting_payment_history import defer_financial_cohort_history
from customer_identity import CUSTOMER_IDENTITY_COLLECTION, decrypt_private_payload
from dashboard_v2_ad_costs import (
    apply_mezan_v2_ad_account_costs,
    bank_commission_amount_available,
    recognized_bank_commission_summary,
    merge_ad_bank_fees_into_dashboard,
)
from dashboard_v2_ads_executive import build_salla_ads_executive_breakdown_cooperative
from dashboard_ads_account_results import build_dashboard_ads_account_results
from dashboard_tiktok_coverage import costed_tiktok_reporting_rows, verified_tiktok_reporting_rows
from operational_tiktok_reporting import build_tiktok_reported_account_rows
from dashboard_ads_costs import DashboardAdsCostCollector
from dashboard_payment_fees import (
    BASIS as PAYMENT_FEE_BASIS, FEE_SOURCE_PROJECTION, attach_fee_source_evidence,
    enforce_dashboard_fee_completeness, load_dashboard_fee_context,
)
from dashboard_ads_periods import SALLA_ORDER_TIMESTAMP_PROJECTION
from payment_method_setup import payment_settings_revision
from payment_method_fee_status import load_fee_setup_context, fee_setup_revision, load_payment_method_setup
from dashboard_snapchat_spend import load_snapchat_dashboard_spend
from integrations_control_center.meta_oauth_security import META_PROVIDER_ID
from integrations_control_center.snapchat_oauth_security import SNAPCHAT_PROVIDER_ID
from integrations_control_center.tiktok_oauth_security import TIKTOK_PROVIDER_ID
from integrations_control_center.google_dashboard_spend import load_google_dashboard_spend
from order_cost_authority import (
    calculate_catalog_line_cost,
    load_order_cost_authority,
    resolve_order_line_cost,
)
from order_currency import (
    SALLA_RAW_CURRENCY_PROJECTION,
    hydrate_order_currency_fields,
    hydrate_order_currency_fields_cooperative,
    order_amount_to_sar,
    order_total_sar,
    summarize_orders_sar_cooperative,
)
from order_status_policy import effective_product_cost, get_policy_map
from product_fulfillment_rules import PRODUCT_RESOURCE_BINDINGS
from product_option_cost_routes import BINDINGS, RESOURCES
from product_catalog_cost_resolution import (
    enrich_current_salla_cost,
    index_current_catalog_products,
    index_current_catalog_products_cooperative,
    normalize_product_name,
    resolve_current_catalog_line_product,
)
from product_v2_details_routes import COST_PROFILES
from product_cost_revision import get_product_cost_revision
from product_v2_routes import PRODUCTS, _number
from recurring_obligations_routes import compute_recurring_obligations_for_range
from resource_governor import ResourcePressure, StageMetric, governor
from salla_marketing_attribution import (
    SALLA_RAW_ATTRIBUTION_PROJECTION,
    attach_projected_salla_attribution,
)
from sold_products_report_v2 import SELECTABLE_STATUSES, load_sold_products, order_matches_status, summarize
from supplier_invoice_reporting_costs import (
    load_supplier_invoice_reporting_costs,
    resolve_supplier_invoice_reporting_cost,
)
from salla_integration.abandoned_carts import (
    AbandonedCartScopeError,
    parse_salla_datetime,
    reconcile_recent_abandoned_carts,
)
from salla_integration.service import SallaError, call_salla
from unified_marketing.dashboard_shadow import build_dashboard_unified_shadow
from unified_marketing.gateway import (
    load_unified_marketing_account_report,
    load_unified_marketing_dashboard_spend,
)


SNAP_FACTS = "mezan_snapchat_performance_daily_v2"
META_FACTS = "mezan_meta_performance_daily_v2"
TIKTOK_FACTS = "mezan_tiktok_performance_daily_v2"
RIYADH_TZ = ZoneInfo("Asia/Riyadh")
PROVIDER_IDS = {
    "snapchat": SNAPCHAT_PROVIDER_ID,
    "meta": META_PROVIDER_ID,
    "tiktok": TIKTOK_PROVIDER_ID,
}
log = logging.getLogger("mezan.dashboard_v2")


def _heavy_dashboard_stage(stage: str):
    """Bound dashboard admission without changing any financial calculation."""
    def decorate(func):
        @functools.wraps(func)
        async def wrapped(*args, **kwargs):
            metric = StageMetric(stage, concurrency=1)
            try:
                with latency_evidence.capture("dashboard" if stage == "dashboard_v2_summary" else ""):
                    async with latency_evidence.admission(governor.heavy("dashboard", task_name=stage)):
                        result = await func(*args, **kwargs)
            except ResourcePressure:
                metric.finish(status="blocked", reason="resource_pressure")
                raise HTTPException(
                    status_code=503,
                    detail={
                        "code": "resource_pressure",
                        "retryable": True,
                        "data_complete": False,
                    },
                )
            except BaseException as exc:
                metric.finish(status="failed", reason=type(exc).__name__)
                raise
            metric.finish(status="complete")
            return result
        return wrapped
    return decorate


async def _gather_dashboard_reads(*reads):
    """Keep child reads inside their parent's admission and execution budget."""
    tasks = [asyncio.ensure_future(read) for read in reads]
    try:
        return await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            if not task.done():
                task.cancel()
        # asyncio.gather alone leaves siblings running after a child fails.
        # Drain them before releasing the governor/cache computation slot.
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


PRODUCT_COST_CATALOG_PROJECTION = {
    "_id": 0,
    "id": 1,
    "salla_product_id": 1,
    "mezan_product_id": 1,
    "name": 1,
    "sku": 1,
    "main_image": 1,
    "cost_price_from_salla": 1,
    "cost_price": 1,
    "cost": 1,
    "variants": 1,
    "options": 1,
    "raw_salla": 1,
    "raw_salla_details": 1,
}

# Keep the whole variant values: their truthiness/type and normalized/raw merge
# order are part of legacy alias resolution. Unrelated descriptions, images and
# option payloads are needed only after a cohort line resolves to a product.
PRODUCT_COST_ALIAS_PROJECTION = {
    "_id": 1,
    "id": 1,
    "salla_product_id": 1,
    "mezan_product_id": 1,
    "name": 1,
    "sku": 1,
    "variants": 1,
    "raw_salla_details.variants": 1,
    "raw_salla_details.skus": 1,
    "raw_salla_details.product_variants": 1,
    "raw_salla.variants": 1,
    "raw_salla.skus": 1,
}


def _today_riyadh() -> date:
    return datetime.now(timezone.utc).astimezone(RIYADH_TZ).date()


def _float(value: Any) -> float:
    try:
        parsed = float(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return parsed


_ARABIC_DIACRITICS_RE = re.compile(r"[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed]")


def _normalize_match_text(value: object) -> str:
    """Normalize presentation variants without changing business semantics.

    Arabic hamza/alef presentation differences are common between Salla status
    labels and saved Mezan settings (for example بانتظار vs بإنتظار). Matching
    should not drop otherwise identical orders because of those orthographic
    variants. The function also removes combining marks/tatweel and collapses
    whitespace, while preserving the actual words and status policy.
    """
    rendered = unicodedata.normalize("NFKC", str(value or "")).casefold()
    rendered = _ARABIC_DIACRITICS_RE.sub("", rendered).replace("ـ", "")
    rendered = rendered.translate(str.maketrans({
        "أ": "ا",
        "إ": "ا",
        "آ": "ا",
        "ٱ": "ا",
    }))
    return " ".join(rendered.split())


def _matches_any(value: str, allowed: list[str]) -> bool:
    if not allowed:
        return True
    normalized = _normalize_match_text(value)
    return any(
        candidate and (
            candidate == normalized
            or candidate in normalized
            or normalized in candidate
        )
        for candidate in (_normalize_match_text(item) for item in allowed)
    )


def _cart_datetime(row: dict[str, Any], *keys: str) -> datetime | None:
    for key in keys:
        value = row.get(key)
        if isinstance(value, date) and not isinstance(value, datetime):
            return datetime.combine(value, datetime.min.time(), tzinfo=RIYADH_TZ)
        parsed = parse_salla_datetime(value)
        if parsed is not None:
            return parsed
    return None


def _cart_day(row: dict[str, Any], *keys: str) -> str:
    parsed = _cart_datetime(row, *keys)
    return parsed.astimezone(RIYADH_TZ).date().isoformat() if parsed else ""


def _cart_activity_at(row: dict[str, Any]) -> datetime | None:
    return _cart_datetime(
        row,
        "cart_updated_at",
        "last_received_at",
        "updated_at",
        "cart_created_at",
        "first_seen_at",
        "created_at",
    )


def _cart_activity_iso(row: dict[str, Any]) -> str | None:
    parsed = _cart_activity_at(row)
    return parsed.astimezone(timezone.utc).isoformat() if parsed else None


def select_abandoned_carts_for_period(
    rows: list[dict[str, Any]],
    *,
    start: str,
    end: str,
) -> tuple[list[dict[str, Any]], int, int]:
    """Return active rows and period counts without changing stored carts."""
    if end < start:
        start, end = end, start
    abandoned_rows = [
        row for row in rows
        if start <= _cart_day(
            row,
            "cart_created_at",
            "first_seen_at",
            "cart_updated_at",
            "last_received_at",
            "updated_at",
            "created_at",
        ) <= end
    ]
    active_period_rows = [
        row for row in rows
        if row.get("purchased") is not True
        and start <= _cart_day(
            row,
            "cart_updated_at",
            "cart_created_at",
            "last_received_at",
            "updated_at",
            "first_seen_at",
            "created_at",
        ) <= end
    ]
    recovered_rows = [
        row for row in rows
        if row.get("purchased") is True
        and start <= _cart_day(row, "cart_updated_at", "updated_at") <= end
    ]
    active_rows = sorted(
        active_period_rows,
        key=lambda row: _cart_activity_at(row) or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    return active_rows, len(abandoned_rows), len(recovered_rows)


@latency_evidence.timed("mongo_cursor_await")
async def _to_list(cursor: Any, length: int) -> list[dict[str, Any]]:
    if hasattr(cursor, "to_list"):
        return await cursor.to_list(length=length)
    return [row async for row in cursor]


def _line_product(
    item: dict[str, Any],
    *,
    products_by_id: dict[str, dict[str, Any]],
    products_by_variant: dict[str, dict[str, Any]],
    products_by_sku: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    return resolve_current_catalog_line_product(
        item,
        products_by_id=products_by_id,
        products_by_variant=products_by_variant,
        products_by_sku=products_by_sku,
    )


def _index_products(
    products: list[dict[str, Any]],
) -> tuple[
    dict[str, dict[str, Any]],
    dict[str, dict[str, Any]],
    dict[str, dict[str, Any]],
]:
    """Index the current full Salla catalog through the shared cost contract."""
    return index_current_catalog_products(products)


def _catalog_alias_signature(product: dict[str, Any]) -> tuple:
    """Identity only; cost edits between reads must remain current costs."""
    def text(value: Any) -> str:
        return str(value or "").strip()

    return (
        *(text(product.get(key)) for key in ("salla_product_id", "mezan_product_id", "id")),
        text(product.get("sku")).casefold(),
        normalize_product_name(product.get("name")),
        tuple((text(row.get("id")), text(row.get("sku")).casefold())
              for row in product.get("variants") or [] if isinstance(row, dict)),
    )


async def _load_cohort_catalog_products(
    db: Any, user_id: str, orders: list[dict[str, Any]],
) -> tuple[list[str], tuple[dict[str, dict[str, Any]], ...]]:
    """Resolve against global aliases, then hydrate only the winning documents.

    Retain the original first-100000 catalog boundary and all its Salla IDs for
    the unchanged companion query scopes/limits. In particular, rebuilding an
    index from the selected subset would change duplicate aliases and make
    globally ambiguous names appear unique.
    """
    if not orders:
        return [], ({}, {}, {})
    aliases = await _to_list(
        db[PRODUCTS].find({"user_id": user_id}, PRODUCT_COST_ALIAS_PROJECTION),
        100000,
    )
    product_ids = [
        str(product.get("salla_product_id") or "").strip()
        for product in aliases
        if str(product.get("salla_product_id") or "").strip()
    ]
    indexes = await index_current_catalog_products_cooperative(aliases)
    del aliases
    selected: dict[Any, dict[str, Any]] = {}
    budget = CPUWorkBudget(COST_PROFIT_BUDGET_MS)
    for order in orders:
        for item in order.get("products") or []:
            await budget.checkpoint()
            if not isinstance(item, dict):
                continue
            product = _line_product(item, products_by_id=indexes[0],
                                    products_by_variant=indexes[1], products_by_sku=indexes[2])
            if product is not None:
                selected[product["_id"]] = product
    if not selected:
        return product_ids, ({}, {}, {})

    rows = await _to_list(
        db[PRODUCTS].find(
            {"user_id": user_id, "_id": {"$in": list(selected)}},
            {**PRODUCT_COST_CATALOG_PROJECTION, "_id": 1},
        ),
        len(selected),
    )
    hydrated: dict[Any, dict[str, Any]] = {}
    for row in rows:
        await budget.checkpoint()
        identity = row["_id"]
        product = enrich_current_salla_cost(row)
        if (identity not in selected or identity in hydrated
                or _catalog_alias_signature(product) != _catalog_alias_signature(selected[identity])):
            break
        product.pop("_id", None)
        hydrated[identity] = product
    else:
        if len(hydrated) == len(selected):
            scoped_indexes = []
            for index in indexes:
                scoped = {}
                for alias, product in index.items():
                    await budget.checkpoint()
                    if product["_id"] in hydrated:
                        scoped[alias] = hydrated[product["_id"]]
                scoped_indexes.append(scoped)
            return product_ids, tuple(scoped_indexes)
    # A sync removed/reidentified a selected document between the two reads.
    # Never calculate from the compact alias row or silently return zero cost.
    raise HTTPException(status_code=503, detail={
        "code": "catalog_changed_during_cost_read", "retryable": True, "data_complete": False,
    })


def _empty_product_cost_result(*, include_product_rows: bool = True) -> dict[str, Any]:
    product_rows, product_profit_summary = (
        _finalize_product_profit_rows({}) if include_product_rows else ([], {})
    )
    return {
        "total": 0.0,
        "breakdown": {source: 0.0 for source in (
            "mezan_v2_base", "mezan_v2_variant", "salla_product_fallback",
            "salla_variant_fallback", "product_components", "selected_options",
        )},
        "source_lines": {},
        "linked_products_count": 0, "missing_products_count": 0,
        "missing_product_cost_count": 0, "missing_all_cost_products_count": 0,
        "missing_all_cost_lines_count": 0, "salla_fallback_products_count": 0,
        "missing_products": [],
        **({"product_rows": product_rows, "product_profit_summary": product_profit_summary}
           if include_product_rows else {}),
        "no_products_orders_count": 0, "incomplete_orders_count": 0,
        "source_contract": {
            "base_precedence": ["mezan_v2_variant", "mezan_v2_base",
                                "salla_variant_fallback", "salla_product_fallback"],
            "always_added": ["product_components", "selected_option_components"],
            "mezan_completion_sources": ["mezan_v2_variant", "mezan_v2_base"],
            "salla_fallback_is_missing_mezan_cost": True,
            "product_sales": "native order lines converted by verified Salla order FX to SAR",
            "product_profit": "product sales minus Mezan V2 product cost; ads/shipping/payment fees are not allocated per product",
        },
    }


def calculate_mezan_v2_line_cost(
    item: dict[str, Any],
    *,
    product: dict[str, Any] | None,
    profile: dict[str, Any] | None,
    product_bindings: list[dict[str, Any]],
    option_bindings: list[dict[str, Any]],
    resources: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Compatibility entry point for the shared catalog calculation."""
    return calculate_catalog_line_cost(
        item,
        product=product,
        profile=profile,
        product_bindings=product_bindings,
        option_bindings=option_bindings,
        resources=resources,
        current_report=True,
    )


def _line_sales_total(item: dict[str, Any], quantity: float) -> float:
    """Return product-line sales using the source total when available.

    Fresh Salla order rows carry ``total`` as the authoritative line amount.
    Older normalized rows may only have a unit ``price`` plus discount/tax, so
    keep a deterministic fallback for them instead of dropping their sales.
    """
    source_total = _number(item.get("total"))
    if source_total is not None:
        return round(max(source_total, 0.0), 4)
    unit_price = _number(item.get("price") or item.get("unit_price")) or 0.0
    discount = _number(item.get("discount")) or 0.0
    tax = _number(item.get("tax")) or 0.0
    return round(max((unit_price * quantity) - discount + tax, 0.0), 4)


def _finalize_product_profit_rows(
    rows: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Shape product-grain dashboard rows without inventing missing profit."""
    items: list[dict[str, Any]] = []
    for raw in rows.values():
        units = max(_float(raw.get("units_sold")), 0.0)
        if units <= 0:
            continue
        known_sales = round(_float(raw.get("total_sales")), 2)
        sales_conversion_complete = bool(
            raw.get("sales_conversion_complete", True)
        )
        sales = known_sales if sales_conversion_complete else None
        accumulated_cost = round(_float(raw.get("total_cost")), 2)
        missing_everywhere = bool(raw.get("missing_everywhere"))
        uses_salla_fallback = bool(raw.get("uses_salla_fallback"))
        mezan_complete = bool(raw.get("mezan_cost_complete"))
        if missing_everywhere:
            cost_status = "missing"
        elif not mezan_complete or uses_salla_fallback:
            cost_status = "salla_fallback"
        else:
            cost_status = "complete"

        # A line can have real option/component/service costs even when its
        # base Mezan cost is still missing.  Keep that known partial cost
        # visible so product-row totals reconcile with the authoritative
        # executive product-cost total.  Profit remains hidden until the full
        # base cost is available; otherwise we would present partial cost as a
        # complete profit calculation.
        partial_cost = cost_status == "missing" and accumulated_cost > 0
        reportable_cost = accumulated_cost if cost_status != "missing" or partial_cost else None
        average_unit_cost = (
            round(reportable_cost / units, 2)
            if reportable_cost is not None and units > 0
            else None
        )
        net_profit = (
            round(sales - reportable_cost, 2)
            if sales is not None
            and reportable_cost is not None
            and cost_status != "missing"
            else None
        )
        items.append({
            "identity": raw.get("identity") or "",
            "salla_product_id": raw.get("salla_product_id") or "",
            "mezan_product_id": raw.get("mezan_product_id") or "",
            "catalog_product_found": bool(raw.get("catalog_product_found")),
            "name": raw.get("name") or "منتج بدون اسم",
            "sku": raw.get("sku") or "",
            "image_url": raw.get("image_url") or "",
            "units_sold": round(units, 2),
            "traffic_sources": traffic_sources(raw, total_units=round(units, 2)),
            "orders_count": int(raw.get("orders_count") or 0),
            "average_unit_cost": average_unit_cost,
            "total_sales": sales,
            "known_total_sales": known_sales,
            "sales_currency_conversion_complete": sales_conversion_complete,
            "total_cost": reportable_cost,
            "net_profit": net_profit,
            "profit_margin_pct": (
                round((net_profit / sales) * 100, 2)
                if net_profit is not None and sales is not None and sales > 0
                else None
            ),
            "cost_status": cost_status,
            "cost_is_partial": partial_cost,
            "uses_salla_fallback": uses_salla_fallback,
            "missing_everywhere": missing_everywhere,
            "cost_sources": sorted(raw.get("cost_sources") or []),
        })

    # "Best selling" is defined by sold quantity. Revenue breaks ties so the
    # result stays deterministic and useful when two products sell equally.
    items.sort(key=lambda row: (
        -_float(row.get("units_sold")),
        -_float(row.get("total_sales")),
        str(row.get("name") or "").casefold(),
    ))
    has_unpriced = any(row["cost_status"] == "missing" for row in items)
    has_fallback = any(row["cost_status"] == "salla_fallback" for row in items)
    has_unconverted_sales = any(
        not row["sales_currency_conversion_complete"] for row in items
    )
    known_total_sales = round(
        sum(_float(row["known_total_sales"]) for row in items),
        2,
    )
    total_sales = None if has_unconverted_sales else known_total_sales
    accumulated_cost = round(sum(_float(raw.get("total_cost")) for raw in rows.values()), 2)
    return items, {
        "product_count": len(items),
        "total_units": round(sum(_float(row["units_sold"]) for row in items), 2),
        "total_sales": total_sales,
        "known_total_sales": known_total_sales,
        "sales_currency_conversion_complete": not has_unconverted_sales,
        "total_cost": accumulated_cost,
        "net_profit": (
            None
            if has_unpriced or has_unconverted_sales
            else round(total_sales - accumulated_cost, 2)
        ),
        "has_unpriced_products": has_unpriced,
        "uses_salla_fallback": has_fallback,
    }


async def _filtered_orders(
    db: Any,
    user_id: str,
    *,
    from_date: str | None,
    to_date: str | None,
    payment_methods: str | None,
    shipping_companies: str | None,
    include_marketing_attribution: bool = False,
    report_statuses: str | None = None,
    cost_collector: DashboardAdsCostCollector | None = None,
    fee_context: dict | None = None,
    persist_settings: bool = True,
) -> list[dict[str, Any]]:
    settings = (await ensure_user_settings(db, user_id) if persist_settings
                else await ensure_user_settings(db, user_id, persist_defaults=False))
    if cost_collector is not None:
        cost_collector.capture_settings(settings)
    query: dict[str, Any] = {"user_id": user_id}
    if from_date or to_date:
        query["order_date"] = {}
        if from_date:
            query["order_date"]["$gte"] = from_date
        if to_date:
            query["order_date"]["$lte"] = to_date
    if settings.get("hide_inferred_date_orders"):
        query["order_date_inferred"] = {"$ne": True}
    orders = await _to_list(
        db.unified_orders.find(query, {"_id": 0, "raw_by_source": 0}),
        100000,
    )
    projected_rows = []
    cutoff = (datetime.combine(date.fromisoformat(to_date), datetime.max.time(), tzinfo=RIYADH_TZ)
              if to_date else datetime.now(timezone.utc))
    if orders:
        # Historical rows predate promoted SAR fields. Fetch only the Salla FX
        # proof and exact item option evidence needed in memory. The executive
        # cost collector additionally needs bounded payment/date proof. No
        # customer fields are loaded and no database write is performed.
        from report_option_recovery import SALLA_REPORT_OPTION_PROJECTION, attach_report_option_evidence_cooperative
        raw_projection = {**SALLA_RAW_CURRENCY_PROJECTION, **SALLA_REPORT_OPTION_PROJECTION,
                          "raw_by_source.salla_direct.payment_method": 1,
                          "raw_by_source.salla_direct.payment.method": 1}
        if include_marketing_attribution:
            raw_projection.update(SALLA_RAW_ATTRIBUTION_PROJECTION)
        if cost_collector is not None:
            raw_projection.update(SALLA_ORDER_TIMESTAMP_PROJECTION)
            raw_projection.update(FEE_SOURCE_PROJECTION)
        if any(financial_cohort_eligibility(order, {}, owner=user_id)["review_required"] for order in orders):
            raw_projection.update(AWAITING_PAYMENT_RAW_PROJECTION)
        # The fee reader already includes the payment object. Mongo rejects
        # an inclusion projection containing both parent and child paths.
        raw_projection = {path: value for path, value in raw_projection.items()
                          if not any(raw_projection.get(".".join(path.split(".")[:index])) == 1
                                     for index in range(1, len(path.split("."))))}
        projected_rows = await _to_list(
            db.unified_orders.find(query, raw_projection),
            100000,
        )
        await attach_report_option_evidence_cooperative(
            orders, projected_rows, checkpoint=CPUWorkBudget(PARSER_BUDGET_MS).checkpoint)
        await hydrate_order_currency_fields_cooperative(
            orders, projected_rows, checkpoint=CPUWorkBudget(PARSER_BUDGET_MS).checkpoint,
        )
        if include_marketing_attribution:
            attach_projected_salla_attribution(orders, projected_rows)
        if cost_collector is not None:
            attach_fee_source_evidence(orders, projected_rows)
    orders = attach_financial_cohort_eligibility(orders, projected_rows, owner=user_id, as_of=cutoff)
    pm_list = [part.strip() for part in (payment_methods or "").split(",") if part.strip()]
    ship_list = [part.strip() for part in (shipping_companies or "").split(",") if part.strip()]
    included_statuses = settings.get("report_included_statuses") or []
    selected = [
        order for order in orders
        if _matches_any(order.get("payment_method", ""), pm_list)
        and _matches_any(order.get("shipping_company", ""), ship_list)
        and (order_matches_status(order, report_statuses.split(","), included_statuses)
             if report_statuses is not None else _matches_any(order.get("order_status", ""), included_statuses))
    ]
    selected = defer_financial_cohort_history(selected)
    for order in selected:
        if order.get(ELIGIBILITY_FIELD) == {"eligible": True, "review_required": False, "reason_code": None}:
            # Existing report callers retain the original row contract when
            # this narrow unpaid-placeholder policy has no effect on the row.
            order.pop(ELIGIBILITY_FIELD)
    if cost_collector is not None:
        cost_collector.capture_fee_context(await load_dashboard_fee_context(
            db, user_id, selected, as_of=to_date, fee_context=fee_context,
        ))
    return selected


async def build_mezan_v2_product_cost(
    db: Any,
    user_id: str,
    orders: list[dict[str, Any]],
) -> dict[str, Any]:
    if not orders:
        return _empty_product_cost_result()
    product_ids, (products_by_id, products_by_variant, products_by_sku) = (
        await _load_cohort_catalog_products(db, user_id, orders)
    )
    profiles = await _to_list(
        db[COST_PROFILES].find(
            {"user_id": user_id, "salla_product_id": {"$in": product_ids}},
            {"_id": 0},
        ),
        max(1, len(product_ids)),
    )
    option_bindings = await _to_list(
        db[BINDINGS].find(
            {"user_id": user_id, "salla_product_id": {"$in": product_ids}},
            {"_id": 0},
        ),
        100000,
    )
    product_bindings = await _to_list(
        db[PRODUCT_RESOURCE_BINDINGS].find(
            {"user_id": user_id, "salla_product_id": {"$in": product_ids}},
            {"_id": 0},
        ),
        100000,
    )
    resource_ids = {
        str(binding.get("resource_id"))
        for binding in option_bindings + product_bindings
        if binding.get("resource_id")
    }
    resource_rows = await _to_list(
        db[RESOURCES].find(
            {"user_id": user_id, "id": {"$in": list(resource_ids)}},
            {"_id": 0},
        ),
        max(1, len(resource_ids)),
    )
    profile_map = {str(row.get("salla_product_id")): row for row in profiles}
    option_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
    product_binding_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in option_bindings:
        option_map[str(row.get("salla_product_id"))].append(row)
    for row in product_bindings:
        product_binding_map[str(row.get("salla_product_id"))].append(row)
    resources = {str(row.get("id")): row for row in resource_rows}
    policy = await get_policy_map(db, user_id)
    authority = await load_order_cost_authority(
        db, user_id, orders, budget=CPUWorkBudget(COST_PROFIT_BUDGET_MS),
    )
    supplier_authority = await load_supplier_invoice_reporting_costs(
        db, user_id, orders, budget=CPUWorkBudget(COST_PROFIT_BUDGET_MS),
    )
    traffic_by_order = await load_product_traffic_sources(db, user_id, orders, budget=CPUWorkBudget(COST_PROFIT_BUDGET_MS))

    totals = defaultdict(float)
    source_lines = defaultdict(int)
    uses_historical_authority = False
    linked_products: set[str] = set()
    missing_products: dict[str, dict[str, Any]] = {}
    salla_fallback_products: set[str] = set()
    missing_all_cost_products: set[str] = set()
    missing_lines = 0
    missing_all_cost_lines = 0
    no_products_orders = 0
    incomplete_orders = 0
    product_profit_rows: dict[str, dict[str, Any]] = {}

    for order in orders:
        raw_order_total = 0.0
        order_parts = defaultdict(float)
        order_product_lines: list[dict[str, Any]] = []
        items = order.get("products") or []
        order_incomplete = not bool(items)
        if not items:
            no_products_orders += 1
        for item in items:
            if not isinstance(item, dict):
                continue
            product = _line_product(
                item,
                products_by_id=products_by_id,
                products_by_variant=products_by_variant,
                products_by_sku=products_by_sku,
            )
            product_id = str((product or {}).get("salla_product_id") or "")
            catalog_result = calculate_mezan_v2_line_cost(
                item,
                product=product,
                profile=profile_map.get(product_id),
                product_bindings=product_binding_map.get(product_id, []),
                option_bindings=option_map.get(product_id, []),
                resources=resources,
            )
            result = resolve_order_line_cost(
                item,
                order_number=str(order.get("order_number") or ""),
                catalog_cost=catalog_result,
                authority=authority,
                product_id=product_id,
                include_service_scope_proof=True,
            )
            if (result.get("historical_cost_verified") or "_report_salla_question_keys" in item) and any(
                reason.startswith("option_selection_unresolved:")
                for reason in catalog_result.get("missing_cost_reasons") or []
            ):
                catalog_result = calculate_catalog_line_cost(
                    item, product=product, profile=profile_map.get(product_id),
                    product_bindings=product_binding_map.get(product_id, []),
                    option_bindings=option_map.get(product_id, []), resources=resources,
                    current_report=True, verified_historical_cost=result, use_recorded_choices=True,
                )
            result = resolve_supplier_invoice_reporting_cost(
                item,
                order_number=str(order.get("order_number") or ""),
                catalog_cost=catalog_result,
                historical_cost=result,
                supplier_authority=supplier_authority,
            )
            uses_historical_authority |= result.get("cost_authority") != "catalog_estimate"
            identity = str(
                product_id
                or item.get("parent_product_id")
                or item.get("product_id")
                or item.get("sku")
                or item.get("variant_id")
                or item.get("name")
                or "unknown"
            ).strip().casefold()
            source_lines[result["base_cost_source"]] += 1
            if result["mezan_cost_complete"]:
                linked_products.add(identity)
            else:
                missing_lines += 1
                order_incomplete = True
                current_missing = missing_products.setdefault(identity, {
                    "identity": identity,
                    "salla_product_id": product_id or str(
                        item.get("parent_product_id")
                        or item.get("product_id")
                        or ""
                    ).strip(),
                    "mezan_product_id": str(
                        (product or {}).get("mezan_product_id") or ""
                    ).strip(),
                    "catalog_product_found": bool(product),
                    "name": (product or {}).get("name") or item.get("name") or "منتج بدون اسم",
                    "sku": item.get("sku") or (product or {}).get("sku") or "",
                    "uses_salla_fallback": False,
                    "missing_everywhere": False,
                    "fallback_sources": set(),
                })
                current_missing["uses_salla_fallback"] = bool(
                    current_missing["uses_salla_fallback"]
                    or result["uses_salla_fallback"]
                )
                current_missing["missing_everywhere"] = bool(
                    current_missing["missing_everywhere"]
                    or not result["base_complete"]
                )
                if result["uses_salla_fallback"]:
                    salla_fallback_products.add(identity)
                    current_missing["fallback_sources"].add(result["base_cost_source"])
                if not result["base_complete"]:
                    missing_all_cost_lines += 1
                    missing_all_cost_products.add(identity)
            raw_order_total += result["line_total"]
            order_parts[result["base_cost_source"]] += result["base_total"]
            order_parts["product_components"] += result["product_components_total"]
            order_parts["selected_options"] += result["selected_options_total"]
            native_line_sales = _line_sales_total(item, result["quantity"])
            order_product_lines.append({
                "identity": identity,
                "salla_product_id": product_id or str(
                    item.get("parent_product_id") or item.get("product_id") or ""
                ).strip(),
                "mezan_product_id": str((product or {}).get("mezan_product_id") or "").strip(),
                "catalog_product_found": bool(product),
                "name": (product or {}).get("name") or item.get("name") or "منتج بدون اسم",
                "sku": item.get("sku") or (product or {}).get("sku") or "",
                "image_url": (
                    (product or {}).get("main_image")
                    or item.get("image_url")
                    or item.get("image")
                    or ""
                ),
                "quantity": result["quantity"],
                "line_sales": order_amount_to_sar(native_line_sales, order),
                "line_cost": result["line_total"],
                "base_complete": result["base_complete"],
                "mezan_cost_complete": result["mezan_cost_complete"],
                "uses_salla_fallback": result["uses_salla_fallback"],
                "base_cost_source": result["base_cost_source"],
            })

        adjusted_total = effective_product_cost(
            {**order, "total_product_cost": raw_order_total},
            policy,
        )
        scale = adjusted_total / raw_order_total if raw_order_total > 0 else 0.0
        totals["total"] += adjusted_total
        for key, amount in order_parts.items():
            totals[key] += amount * scale
        # Apply the same return/cancellation scale used by the authoritative
        # product-cost total. Missing-cost orders have no cost denominator, so
        # retain their sold quantity and sales to surface them for correction.
        product_scale = scale if raw_order_total > 0 else 1.0
        seen_in_order: set[str] = set()
        for line in order_product_lines:
            if product_scale <= 0:
                continue
            identity = str(line["identity"])
            row = product_profit_rows.setdefault(identity, {
                "identity": identity,
                "salla_product_id": line["salla_product_id"],
                "mezan_product_id": line["mezan_product_id"],
                "catalog_product_found": line["catalog_product_found"],
                "name": line["name"],
                "sku": line["sku"],
                "image_url": line["image_url"],
                "units_sold": 0.0,
                "orders_count": 0,
                "total_sales": 0.0,
                "sales_conversion_complete": True,
                "total_cost": 0.0,
                "mezan_cost_complete": True,
                "uses_salla_fallback": False,
                "missing_everywhere": False,
                "cost_sources": set(),
            })
            row["units_sold"] += _float(line["quantity"]) * product_scale
            add_traffic_units(row, traffic_by_order.get(id(order)) or resolve_traffic_source(order), _float(line["quantity"]) * product_scale)
            if line["line_sales"] is None:
                row["sales_conversion_complete"] = False
            else:
                row["total_sales"] += _float(line["line_sales"]) * product_scale
            row["total_cost"] += _float(line["line_cost"]) * product_scale
            row["mezan_cost_complete"] = bool(
                row["mezan_cost_complete"] and line["mezan_cost_complete"]
            )
            row["uses_salla_fallback"] = bool(
                row["uses_salla_fallback"] or line["uses_salla_fallback"]
            )
            row["missing_everywhere"] = bool(
                row["missing_everywhere"] or not line["base_complete"]
            )
            row["cost_sources"].add(str(line["base_cost_source"]))
            if not row["image_url"] and line["image_url"]:
                row["image_url"] = line["image_url"]
            if identity not in seen_in_order:
                row["orders_count"] += 1
                seen_in_order.add(identity)
        if order_incomplete:
            incomplete_orders += 1

    missing_product_rows = []
    for row in missing_products.values():
        missing_product_rows.append({
            **row,
            "fallback_sources": sorted(row["fallback_sources"]),
        })
    missing_product_rows.sort(key=lambda row: (str(row.get("name") or "").casefold(), row["identity"]))
    product_rows, product_profit_summary = _finalize_product_profit_rows(product_profit_rows)

    return {
        "total": round(totals["total"], 2),
        "breakdown": {
            "mezan_v2_base": round(totals["mezan_v2_base"], 2),
            "mezan_v2_variant": round(totals["mezan_v2_variant"], 2),
            "salla_product_fallback": round(totals["salla_product_fallback"], 2),
            "salla_variant_fallback": round(totals["salla_variant_fallback"], 2),
            "product_components": round(totals["product_components"], 2),
            "selected_options": round(totals["selected_options"], 2),
            **{
                source: round(totals[source], 2)
                for source in source_lines
                if source not in {
                    "mezan_v2_base", "mezan_v2_variant", "salla_product_fallback",
                    "salla_variant_fallback", "product_components", "selected_options", "missing",
                }
            },
        },
        "source_lines": dict(source_lines),
        "linked_products_count": len(linked_products - set(missing_products)),
        "missing_products_count": len(missing_products),
        "missing_product_cost_count": missing_lines,
        "missing_all_cost_products_count": len(missing_all_cost_products),
        "missing_all_cost_lines_count": missing_all_cost_lines,
        "salla_fallback_products_count": len(salla_fallback_products),
        "missing_products": missing_product_rows,
        "product_rows": product_rows,
        "product_profit_summary": product_profit_summary,
        "no_products_orders_count": no_products_orders,
        "incomplete_orders_count": incomplete_orders,
        "source_contract": {
            "base_precedence": [
                "mezan_v2_variant",
                "mezan_v2_base",
                "salla_variant_fallback",
                "salla_product_fallback",
            ],
            # Keep the established catalog-only response byte-compatible.
            # Describe historical rules when this cohort actually uses them.
            **({
                "catalog_additions": ["product_components", "selected_option_components"],
                "historical_cost_authority": "preserved bundle and approved correction authority; received ordinary components use approved supplier invoices",
                "missing_bundle_authority": "incomplete; never current parent fallback",
                "cost_currency": "SAR; independent of order sales currency",
            } if uses_historical_authority else {
                "always_added": ["product_components", "selected_option_components"],
            }),
            **({
                "supplier_receipt_cost_authority": "approved invoice net cost once per received component; current catalog for uncovered units",
                "supplier_receipt_date_basis": "selected sales cohort; no invoice approval range filter",
            } if "supplier_invoice" in source_lines else {}),
            "mezan_completion_sources": (["order_snapshot", "bundle_snapshot"] if uses_historical_authority else []) + (["supplier_invoice"] if "supplier_invoice" in source_lines else []) + ["mezan_v2_variant", "mezan_v2_base"],
            "salla_fallback_is_missing_mezan_cost": True,
            "product_sales": "native order lines converted by verified Salla order FX to SAR",
            "product_profit": "product sales minus Mezan V2 product cost; ads/shipping/payment fees are not allocated per product",
        },
    }


async def build_mezan_v2_product_cost_cooperative(
    db: Any,
    user_id: str,
    orders: list[dict[str, Any]],
    *,
    include_product_rows: bool = True,
    cost_collector: DashboardAdsCostCollector | None = None,
    parallel_order_cost_reads: bool = False,
) -> dict[str, Any]:
    if not orders:
        return _empty_product_cost_result(include_product_rows=include_product_rows)
    from operational_demand_refresh import refresh_stage

    with refresh_stage("profit_product_catalog"):
        product_ids, (products_by_id, products_by_variant, products_by_sku) = (
            await _load_cohort_catalog_products(db, user_id, orders)
        )
    with refresh_stage("profit_product_inputs"):
        profiles = await _to_list(
            db[COST_PROFILES].find(
                {"user_id": user_id, "salla_product_id": {"$in": product_ids}},
                {"_id": 0},
            ),
            max(1, len(product_ids)),
        )
        option_bindings = await _to_list(
            db[BINDINGS].find(
                {"user_id": user_id, "salla_product_id": {"$in": product_ids}},
                {"_id": 0},
            ),
            100000,
        )
        product_bindings = await _to_list(
            db[PRODUCT_RESOURCE_BINDINGS].find(
                {"user_id": user_id, "salla_product_id": {"$in": product_ids}},
                {"_id": 0},
            ),
            100000,
        )
        resource_ids = {
            str(binding.get("resource_id"))
            for binding in option_bindings + product_bindings
            if binding.get("resource_id")
        }
        resource_rows = await _to_list(
            db[RESOURCES].find(
                {"user_id": user_id, "id": {"$in": list(resource_ids)}},
                {"_id": 0},
            ),
            max(1, len(resource_ids)),
        )
        profile_map = {str(row.get("salla_product_id")): row for row in profiles}
        option_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
        product_binding_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in option_bindings:
            option_map[str(row.get("salla_product_id"))].append(row)
        for row in product_bindings:
            product_binding_map[str(row.get("salla_product_id"))].append(row)
        resources = {str(row.get("id")): row for row in resource_rows}
        policy = await get_policy_map(db, user_id)
    with refresh_stage("profit_product_authority"):
        authority = await load_order_cost_authority(
            db, user_id, orders, budget=CPUWorkBudget(COST_PROFIT_BUDGET_MS),
            parallel_reads=parallel_order_cost_reads,
        )
    with refresh_stage("profit_product_supplier"):
        supplier_authority = await load_supplier_invoice_reporting_costs(
            db, user_id, orders, budget=CPUWorkBudget(COST_PROFIT_BUDGET_MS),
        )
    traffic_by_order = (
        await load_product_traffic_sources(db, user_id, orders, budget=CPUWorkBudget(COST_PROFIT_BUDGET_MS))
        if include_product_rows else {}
    )

    with refresh_stage("profit_product_reduce"):
        totals = defaultdict(float)
        source_lines = defaultdict(int)
        uses_historical_authority = False
        linked_products: set[str] = set()
        missing_products: dict[str, dict[str, Any]] = {}
        salla_fallback_products: set[str] = set()
        missing_all_cost_products: set[str] = set()
        missing_lines = 0
        missing_all_cost_lines = 0
        no_products_orders = 0
        incomplete_orders = 0
        product_profit_rows: dict[str, dict[str, Any]] = {}

        budget = CPUWorkBudget(COST_PROFIT_BUDGET_MS)
        for order in orders:
            await budget.checkpoint()
            if cost_collector is not None:
                cost_collector.begin_order(order)
            raw_order_total = 0.0
            order_parts = defaultdict(float)
            order_product_lines: list[dict[str, Any]] = []
            items = order.get("products") or []
            order_incomplete = not bool(items)
            if not items:
                no_products_orders += 1
            for item in items:
                if not isinstance(item, dict):
                    continue
                product = _line_product(
                    item,
                    products_by_id=products_by_id,
                    products_by_variant=products_by_variant,
                    products_by_sku=products_by_sku,
                )
                product_id = str((product or {}).get("salla_product_id") or "")
                catalog_result = calculate_mezan_v2_line_cost(
                    item,
                    product=product,
                    profile=profile_map.get(product_id),
                    product_bindings=product_binding_map.get(product_id, []),
                    option_bindings=option_map.get(product_id, []),
                    resources=resources,
                )
                result = resolve_order_line_cost(
                    item,
                    order_number=str(order.get("order_number") or ""),
                    catalog_cost=catalog_result,
                    authority=authority,
                    product_id=product_id,
                    include_service_scope_proof=True,
                )
                if (result.get("historical_cost_verified") or "_report_salla_question_keys" in item) and any(
                    reason.startswith("option_selection_unresolved:")
                    for reason in catalog_result.get("missing_cost_reasons") or []
                ):
                    catalog_result = calculate_catalog_line_cost(
                        item, product=product, profile=profile_map.get(product_id),
                        product_bindings=product_binding_map.get(product_id, []),
                        option_bindings=option_map.get(product_id, []), resources=resources,
                        current_report=True, verified_historical_cost=result, use_recorded_choices=True,
                    )
                result = resolve_supplier_invoice_reporting_cost(
                    item,
                    order_number=str(order.get("order_number") or ""),
                    catalog_cost=catalog_result,
                    historical_cost=result,
                    supplier_authority=supplier_authority,
                )
                if cost_collector is not None:
                    cost_collector.observe_line(order, item, result)
                uses_historical_authority |= result.get("cost_authority") != "catalog_estimate"
                identity = str(
                    product_id
                    or item.get("parent_product_id")
                    or item.get("product_id")
                    or item.get("sku")
                    or item.get("variant_id")
                    or item.get("name")
                    or "unknown"
                ).strip().casefold()
                source_lines[result["base_cost_source"]] += 1
                if result["mezan_cost_complete"]:
                    linked_products.add(identity)
                else:
                    missing_lines += 1
                    order_incomplete = True
                    current_missing = missing_products.setdefault(identity, {
                        "identity": identity,
                        "salla_product_id": product_id or str(
                            item.get("parent_product_id")
                            or item.get("product_id")
                            or ""
                        ).strip(),
                        "mezan_product_id": str(
                            (product or {}).get("mezan_product_id") or ""
                        ).strip(),
                        "catalog_product_found": bool(product),
                        "name": (product or {}).get("name") or item.get("name") or "منتج بدون اسم",
                        "sku": item.get("sku") or (product or {}).get("sku") or "",
                        "uses_salla_fallback": False,
                        "missing_everywhere": False,
                        "fallback_sources": set(),
                    })
                    current_missing["uses_salla_fallback"] = bool(
                        current_missing["uses_salla_fallback"]
                        or result["uses_salla_fallback"]
                    )
                    current_missing["missing_everywhere"] = bool(
                        current_missing["missing_everywhere"]
                        or not result["base_complete"]
                    )
                    if result["uses_salla_fallback"]:
                        salla_fallback_products.add(identity)
                        current_missing["fallback_sources"].add(result["base_cost_source"])
                    if not result["base_complete"]:
                        missing_all_cost_lines += 1
                        missing_all_cost_products.add(identity)
                raw_order_total += result["line_total"]
                order_parts[result["base_cost_source"]] += result["base_total"]
                order_parts["product_components"] += result["product_components_total"]
                order_parts["selected_options"] += result["selected_options_total"]
                if not include_product_rows:
                    continue
                native_line_sales = _line_sales_total(item, result["quantity"])
                order_product_lines.append({
                    "identity": identity,
                    "salla_product_id": product_id or str(
                        item.get("parent_product_id") or item.get("product_id") or ""
                    ).strip(),
                    "mezan_product_id": str((product or {}).get("mezan_product_id") or "").strip(),
                    "catalog_product_found": bool(product),
                    "name": (product or {}).get("name") or item.get("name") or "منتج بدون اسم",
                    "sku": item.get("sku") or (product or {}).get("sku") or "",
                    "image_url": (
                        (product or {}).get("main_image")
                        or item.get("image_url")
                        or item.get("image")
                        or ""
                    ),
                    "quantity": result["quantity"],
                    "line_sales": order_amount_to_sar(native_line_sales, order),
                    "line_cost": result["line_total"],
                    "base_complete": result["base_complete"],
                    "mezan_cost_complete": result["mezan_cost_complete"],
                    "uses_salla_fallback": result["uses_salla_fallback"],
                    "base_cost_source": result["base_cost_source"],
                })

            adjusted_total = effective_product_cost(
                {**order, "total_product_cost": raw_order_total},
                policy,
            )
            if cost_collector is not None:
                cost_collector.finish_order(order, adjusted_total)
            scale = adjusted_total / raw_order_total if raw_order_total > 0 else 0.0
            totals["total"] += adjusted_total
            for key, amount in order_parts.items():
                totals[key] += amount * scale
            # Apply the same return/cancellation scale used by the authoritative
            # product-cost total. Missing-cost orders have no cost denominator, so
            # retain their sold quantity and sales to surface them for correction.
            product_scale = scale if raw_order_total > 0 else 1.0
            seen_in_order: set[str] = set()
            for line in order_product_lines:
                if product_scale <= 0:
                    continue
                identity = str(line["identity"])
                row = product_profit_rows.setdefault(identity, {
                    "identity": identity,
                    "salla_product_id": line["salla_product_id"],
                    "mezan_product_id": line["mezan_product_id"],
                    "catalog_product_found": line["catalog_product_found"],
                    "name": line["name"],
                    "sku": line["sku"],
                    "image_url": line["image_url"],
                    "units_sold": 0.0,
                    "orders_count": 0,
                    "total_sales": 0.0,
                    "sales_conversion_complete": True,
                    "total_cost": 0.0,
                    "mezan_cost_complete": True,
                    "uses_salla_fallback": False,
                    "missing_everywhere": False,
                    "cost_sources": set(),
                })
                row["units_sold"] += _float(line["quantity"]) * product_scale
                add_traffic_units(row, traffic_by_order.get(id(order)) or resolve_traffic_source(order), _float(line["quantity"]) * product_scale)
                if line["line_sales"] is None:
                    row["sales_conversion_complete"] = False
                else:
                    row["total_sales"] += _float(line["line_sales"]) * product_scale
                row["total_cost"] += _float(line["line_cost"]) * product_scale
                row["mezan_cost_complete"] = bool(
                    row["mezan_cost_complete"] and line["mezan_cost_complete"]
                )
                row["uses_salla_fallback"] = bool(
                    row["uses_salla_fallback"] or line["uses_salla_fallback"]
                )
                row["missing_everywhere"] = bool(
                    row["missing_everywhere"] or not line["base_complete"]
                )
                row["cost_sources"].add(str(line["base_cost_source"]))
                if not row["image_url"] and line["image_url"]:
                    row["image_url"] = line["image_url"]
                if identity not in seen_in_order:
                    row["orders_count"] += 1
                    seen_in_order.add(identity)
            if order_incomplete:
                incomplete_orders += 1

        missing_product_rows = []
        for row in missing_products.values():
            missing_product_rows.append({
                **row,
                "fallback_sources": sorted(row["fallback_sources"]),
            })
        missing_product_rows.sort(key=lambda row: (str(row.get("name") or "").casefold(), row["identity"]))
        product_rows, product_profit_summary = (
            _finalize_product_profit_rows(product_profit_rows)
            if include_product_rows else ([], {})
        )

        return {
            "total": round(totals["total"], 2),
            "breakdown": {
                "mezan_v2_base": round(totals["mezan_v2_base"], 2),
                "mezan_v2_variant": round(totals["mezan_v2_variant"], 2),
                "salla_product_fallback": round(totals["salla_product_fallback"], 2),
                "salla_variant_fallback": round(totals["salla_variant_fallback"], 2),
                "product_components": round(totals["product_components"], 2),
                "selected_options": round(totals["selected_options"], 2),
                **{
                    source: round(totals[source], 2)
                    for source in source_lines
                    if source not in {
                        "mezan_v2_base", "mezan_v2_variant", "salla_product_fallback",
                        "salla_variant_fallback", "product_components", "selected_options", "missing",
                    }
                },
            },
            "source_lines": dict(source_lines),
            "linked_products_count": len(linked_products - set(missing_products)),
            "missing_products_count": len(missing_products),
            "missing_product_cost_count": missing_lines,
            "missing_all_cost_products_count": len(missing_all_cost_products),
            "missing_all_cost_lines_count": missing_all_cost_lines,
            "salla_fallback_products_count": len(salla_fallback_products),
            "missing_products": missing_product_rows,
            **({
                "product_rows": product_rows,
                "product_profit_summary": product_profit_summary,
            } if include_product_rows else {}),
            "no_products_orders_count": no_products_orders,
            "incomplete_orders_count": incomplete_orders,
            "source_contract": {
                "base_precedence": [
                    "mezan_v2_variant",
                    "mezan_v2_base",
                    "salla_variant_fallback",
                    "salla_product_fallback",
                ],
                # Keep the established catalog-only response byte-compatible.
                # Describe historical rules when this cohort actually uses them.
                **({
                    "catalog_additions": ["product_components", "selected_option_components"],
                    "historical_cost_authority": "preserved bundle and approved correction authority; received ordinary components use approved supplier invoices",
                    "missing_bundle_authority": "incomplete; never current parent fallback",
                    "cost_currency": "SAR; independent of order sales currency",
                } if uses_historical_authority else {
                    "always_added": ["product_components", "selected_option_components"],
                }),
                **({
                    "supplier_receipt_cost_authority": "approved invoice net cost once per received component; current catalog for uncovered units",
                    "supplier_receipt_date_basis": "selected sales cohort; no invoice approval range filter",
                } if "supplier_invoice" in source_lines else {}),
                "mezan_completion_sources": (["order_snapshot", "bundle_snapshot"] if uses_historical_authority else []) + (["supplier_invoice"] if "supplier_invoice" in source_lines else []) + ["mezan_v2_variant", "mezan_v2_base"],
                "salla_fallback_is_missing_mezan_cost": True,
                "product_sales": "native order lines converted by verified Salla order FX to SAR",
                "product_profit": "product sales minus Mezan V2 product cost; ads/shipping/payment fees are not allocated per product",
            },
        }


async def _selected_account_ids(db: Any, user_id: str, provider: str) -> list[str]:
    query: dict[str, Any] = {
        "user_id": user_id,
        "provider": PROVIDER_IDS[provider],
        "connection_status": "connected",
        "connection_provenance": "api_connection",
    }
    if provider in {"snapchat", "meta"}:
        query["mezan_selected"] = True
    rows = await _to_list(
        db.mezan_integration_accounts_v2.find(
            query,
            {"_id": 0, "ad_account_id": 1, "external_account_id": 1, "display_name": 1},
        ),
        200,
    )
    return [
        str(row.get("ad_account_id") or row.get("external_account_id"))
        for row in rows
        if row.get("ad_account_id") or row.get("external_account_id")
    ]


async def _provider_rows(
    db: Any,
    user_id: str,
    provider: str,
    start: str,
    end: str,
    *, account_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    collections = {"snapchat": SNAP_FACTS, "meta": META_FACTS, "tiktok": TIKTOK_FACTS}
    if account_ids is None:
        account_ids = await _selected_account_ids(db, user_id, provider)
    if not account_ids:
        return []
    query: dict[str, Any] = {
        "user_id": user_id,
        "provider": PROVIDER_IDS[provider],
        "ad_account_id": {"$in": account_ids},
        "date": {"$gte": start, "$lte": end},
    }
    if provider == "snapchat":
        query["entity_type"] = "ad_account"
    return await _to_list(db[collections[provider]].find(query, {"_id": 0}), 100000)


def _aggregate_provider_rows(rows: list[dict[str, Any]], start: str, end: str) -> dict[str, Any]:
    selected = [row for row in rows if start <= str(row.get("date") or "") <= end]
    spend = sum(_float(
        row.get("effective_spend_sar")
        if row.get("effective_spend_sar") is not None
        else row.get("spend_sar")
    ) for row in selected)
    orders = sum(
        _float(
            row.get("purchases")
            if row.get("purchases") is not None
            else row.get("conversions")
            if row.get("conversions") is not None
            else (row.get("metrics") or {}).get("conversion_purchases")
        )
        for row in selected
    )
    revenue = sum(_float(row.get("purchase_value_sar")) for row in selected)
    impressions = sum(
        int(_float(row.get("impressions") if row.get("impressions") is not None else (row.get("metrics") or {}).get("impressions")))
        for row in selected
    )
    clicks = sum(
        int(_float(row.get("clicks") if row.get("clicks") is not None else (row.get("metrics") or {}).get("swipes")))
        for row in selected
    )
    return {
        "spend": round(spend, 2),
        "orders": int(round(orders)),
        "revenue": round(revenue, 2),
        "impressions": impressions,
        "clicks": clicks,
        "roas": round(revenue / spend, 2) if spend > 0 else 0.0,
        "cpa": round(spend / orders, 2) if orders > 0 else 0.0,
        "cost_per_order": round(spend / orders, 2) if spend > 0 and orders > 0 else None,
        "cpc": round(spend / clicks, 2) if clicks > 0 else 0.0,
        "cpm": round(spend / impressions * 1000, 2) if impressions > 0 else 0.0,
        "ctr": round(clicks / impressions * 100, 2) if impressions > 0 else 0.0,
    }


def _build_snapchat_account_summaries(
    rows: list[dict[str, Any]],
    accounts_meta: list[dict[str, Any]],
    *,
    month_start: str,
    today: str,
) -> list[dict[str, Any]]:
    """Return account-grain Snapchat KPIs without cross-account mixing."""
    by_account: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        account_id = str(row.get("ad_account_id") or "").strip()
        if account_id:
            by_account[account_id].append(row)

    total_spend = sum(_float(
        row.get("effective_spend_sar")
        if row.get("effective_spend_sar") is not None
        else row.get("spend_sar")
    ) for row in rows)
    accounts: list[dict[str, Any]] = []
    for meta in accounts_meta:
        account_id = str(
            meta.get("ad_account_id") or meta.get("external_account_id") or ""
        ).strip()
        if not account_id:
            continue
        account_rows = by_account.get(account_id, [])
        month_metrics = _aggregate_provider_rows(
            account_rows, month_start, today
        )
        today_metrics = _aggregate_provider_rows(account_rows, today, today)
        latest = max(
            (
                str(row.get("updated_at") or row.get("fetched_at") or "")
                for row in account_rows
                if row.get("updated_at") or row.get("fetched_at")
            ),
            default="",
        )
        first_fact = account_rows[0] if account_rows else {}
        currency = str(
            meta.get("currency") or first_fact.get("currency") or "SAR"
        ).upper()
        account_timezone = str(
            meta.get("timezone")
            or first_fact.get("account_timezone")
            or "Asia/Riyadh"
        )
        accounts.append({
            "id": account_id,
            "external_account_id": account_id,
            "name": meta.get("display_name") or account_id,
            "currency": currency,
            "timezone": account_timezone,
            "today": {"date": today, **today_metrics},
            "month": {"start": month_start, **month_metrics},
            # Backward-compatible aliases used by the compact legacy view.
            "spend": month_metrics["spend"],
            "orders": month_metrics["orders"],
            "revenue": month_metrics["revenue"],
            "roas": month_metrics["roas"],
            "cost_per_order": month_metrics["cost_per_order"],
            "spend_share_pct": round(
                month_metrics["spend"] / total_spend * 100, 2
            ) if total_spend > 0 else 0.0,
            "last_fetched_at": latest or None,
            "credit_limit": None,
            "open_debt": 0,
        })
    return accounts


async def build_mezan_v2_ads(
    db: Any,
    user_id: str,
    *,
    from_date: str | None,
    to_date: str | None,
    include_account_ids: bool = False,
) -> dict[str, Any]:
    today = _today_riyadh()
    start_text = from_date or today.isoformat()
    end_text = to_date or start_text
    try:
        start_date = date.fromisoformat(start_text)
        end_date = date.fromisoformat(end_text)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="invalid_date_range") from exc
    if end_date < start_date or (end_date - start_date).days + 1 > 90:
        raise HTTPException(status_code=422, detail="invalid_date_range")
    start = start_date.isoformat()
    end = end_date.isoformat()
    snapchat = await load_unified_marketing_dashboard_spend(
        db,
        user_id,
        provider="snapchat_ads",
        date_from=start_date,
        date_to=end_date,
        timezone_name="Asia/Riyadh",
    )
    tiktok_accounts = await _selected_account_ids(db, user_id, "tiktok")
    raw_platform_rows = {
        "meta": await _provider_rows(db, user_id, "meta", start, end),
        "tiktok": await _provider_rows(db, user_id, "tiktok", start, end, account_ids=tiktok_accounts),
        "snapchat": [],
    }
    tiktok_coverage, raw_platform_rows["tiktok"] = verified_tiktok_reporting_rows(
        tiktok_accounts, start, end, raw_platform_rows["tiktok"]
    )
    google = await load_google_dashboard_spend(
        db, user_id, date_from=start_date, date_to=end_date,
    )
    if google.get("fee_rows"):
        raw_platform_rows["google"] = google["fee_rows"]
    # Cost proof is required in addition to verified account/day source proof.
    account_costs = await apply_mezan_v2_ad_account_costs(
        db,
        user_id,
        raw_platform_rows,
    )
    base_cost_coverage = account_costs.get("coverage") or {}
    base_cost_complete = base_cost_coverage.get("complete") is True
    platform_rows = dict(account_costs["platform_rows"])
    platform_rows.pop("google", None)  # Google spend already has one canonical breakdown key.
    tiktok_coverage, platform_rows["tiktok"] = costed_tiktok_reporting_rows(
        tiktok_accounts, start, end, tiktok_coverage, platform_rows["tiktok"]
    )
    tiktok_verified_by_day: dict[str, set[str]] = defaultdict(set)
    for row in platform_rows["tiktok"]:
        tiktok_verified_by_day[str(row["date"])].add(str(row["ad_account_id"]))
    tiktok_expected_ids = set(tiktok_accounts)
    tiktok_incomplete = not tiktok_coverage["coverage_complete"]
    platform_rows["snapchat"] = list(snapchat.get("rows") or [])
    breakdown = {
        provider: round(sum(_float(
            row.get("effective_spend_sar")
            if row.get("effective_spend_sar") is not None
            else row.get("spend_sar")
        ) for row in rows), 2)
        for provider, rows in platform_rows.items()
        if provider != "snapchat"
    }
    breakdown["snapchat"] = snapchat.get("total_sar")
    google_quality = google["quality"]
    # Retain the single compatibility key: adding another numeric alias here
    # would double-count Google in totals and the cost-breakdown endpoint.
    breakdown["google_transitional"] = google["total_sar"]
    snap_quality = snapchat.get("quality") if isinstance(snapchat.get("quality"), dict) else {}
    amount_complete = snap_quality.get("amount_complete") is True
    amount_available = (
        amount_complete or snap_quality.get("amount_available") is True
    )
    provisional_amount = (
        amount_available
        and not amount_complete
        and snap_quality.get("provisional") is True
    )
    bank_commissions: dict[str, Any] | None = None
    if amount_available:
        base_bank = {
            key: value for key, value in account_costs.items()
            if key not in {"platform_rows", "configuration_read_complete"}
        }
        snap_bank = snapchat.get("bank_commissions") or {}
        base_fee_available = bank_commission_amount_available(base_bank)
        snap_fee_available = bank_commission_amount_available(snap_bank)
        google_native_allocated = bool(google.get("fee_rows")) and all(
            source == "native" for source in google["daily_sources"].values()
        )
        google_fee_covered = (
            google_quality.get("data_state") == "not_required" or google_native_allocated
            or (google_quality.get("amount_complete") is True and google["total_sar"] == 0)
        )
        fee_coverage_complete = (
            base_fee_available and snap_fee_available and not tiktok_incomplete
            and google_fee_covered
        )
        base_accounts = list(base_bank.get("accounts") or [])
        snap_accounts = list(snap_bank.get("accounts") or [])
        bank_commissions = {
            **base_bank,
            "accounts": base_accounts + snap_accounts,
            "total_fee_sar": (
                round(float(base_bank["total_fee_sar"]) + float(snap_bank["total_fee_sar"]), 2)
                if fee_coverage_complete else None
            ),
            "fee_subject_spend_sar": round(
                _float(base_bank.get("fee_subject_spend_sar"))
                + _float(snap_bank.get("fee_subject_spend_sar")),
                2,
            ),
            "total_effective_spend_sar": round(
                _float(base_bank.get("total_effective_spend_sar"))
                + _float(snap_bank.get("total_effective_spend_sar")),
                2,
            ),
            "coverage": {
                "meta_tiktok": base_bank.get("coverage") or {},
                "snapchat": snap_bank.get("coverage") or {},
                "complete": fee_coverage_complete,
                "tiktok_reporting_complete": not tiktok_incomplete,
                "meta_tiktok_fee_available": base_fee_available,
                "snapchat_fee_available": snap_fee_available,
                "google_fee_covered": google_fee_covered,
                "provisional": provisional_amount,
            },
            "google_transitional_spend_sar": breakdown["google_transitional"],
            "google_account_allocation": (
                "native_account_day" if google_native_allocated else
                "not_required" if google_quality["data_state"] == "not_required" else "not_available"
            ),
        }
        if not fee_coverage_complete:
            recognized = recognized_bank_commission_summary(account_costs, snap_bank)
            if recognized:
                bank_commissions["recognized_commissions"] = recognized
    else:
        # A missing Snapchat amount does not erase fees proved for other
        # accounts. The full spend and commission totals remain unavailable.
        recognized = recognized_bank_commission_summary(
            account_costs, snapchat.get("bank_commissions")
        )
        if recognized and recognized["accounts"]:
            bank_commissions = {
                "accounts": recognized["accounts"], "total_fee_sar": None,
                "coverage": {"complete": False},
                "recognized_commissions": recognized,
            }
    history_by_date: dict[str, dict[str, float | None]] = {
        (start_date + timedelta(days=offset)).isoformat(): {
            "snapchat": (snapchat.get("daily_sar") or {}).get(
                (start_date + timedelta(days=offset)).isoformat()
            ),
            "meta": 0.0,
            "tiktok": 0.0,
            "google": google["daily_sar"].get((start_date + timedelta(days=offset)).isoformat()),
        }
        for offset in range((end_date - start_date).days + 1)
    }
    for provider, rows in platform_rows.items():
        if provider == "snapchat":
            continue
        for row in rows:
            row_date = str(row.get("date") or "")[:10]
            if row_date not in history_by_date:
                continue
            history_by_date[row_date][provider] = _float(history_by_date[row_date][provider]) + _float(
                row.get("effective_spend_sar")
                if row.get("effective_spend_sar") is not None
                else row.get("spend_sar")
            )
    tiktok_daily_known_subtotals_sar: dict[str, float | None] = {}
    if tiktok_expected_ids:
        for row_date, values in history_by_date.items():
            verified_ids = tiktok_verified_by_day.get(row_date, set())
            tiktok_daily_known_subtotals_sar[row_date] = (
                round(_float(values["tiktok"]), 2) if verified_ids else None
            )
            if (verified_ids != tiktok_expected_ids
                    or len(tiktok_expected_ids) != len(tiktok_accounts)):
                values["tiktok"] = None
    history = [
        {
            "date": row_date,
            **{
                provider: (round(amount, 2) if amount is not None else None)
                for provider, amount in values.items()
            },
        }
        for row_date, values in sorted(history_by_date.items())
    ]
    provider_metrics = {
        provider: _aggregate_provider_rows(rows, start, end)
        for provider, rows in platform_rows.items()
        if provider != "snapchat"
    }
    provider_metrics["google"] = {"spend": google["total_sar"], **google_quality}
    if tiktok_coverage["accounts_expected"]:
        # Keep the legacy breakdown as a known subtotal for existing readers.
        # The provider KPI surface must not present it as a full amount.
        tiktok_metrics = provider_metrics["tiktok"]
        tiktok_metrics.update(tiktok_coverage)
        tiktok_metrics["known_subtotal_sar"] = (
            breakdown["tiktok"] if tiktok_coverage["covered_account_days"] else None
        )
        tiktok_metrics["amount_complete"] = not tiktok_incomplete
        tiktok_metrics["amount_available"] = not tiktok_incomplete
        if tiktok_incomplete:
            tiktok_metrics.update({key: None for key in (
                "spend", "orders", "revenue", "impressions", "clicks",
                "roas", "cpa", "cost_per_order", "cpc", "cpm", "ctr",
            )})
    if amount_available:
        provider_metrics["snapchat"] = _aggregate_provider_rows(
            platform_rows["snapchat"], start, end
        )
        # Current operational observations prove spend only. A portfolio with
        # one such account has unknown aggregate provider conversion metrics;
        # the legacy reducer's numeric defaults must not manufacture zeros.
        if {"snapchat_operational_no_activity_observed", "snapchat_operational_hour_observation"}.intersection(
                snap_quality.get("reason_codes") or []):
            provider_metrics["snapchat"].update({key: None for key in (
                "orders", "revenue", "impressions", "clicks", "roas", "cpa",
                "cost_per_order", "cpc", "cpm", "ctr")})
            provider_metrics["snapchat"]["platform_reported_metrics_complete"] = False
    else:
        provider_metrics["snapchat"] = {
            key: None
            for key in (
                "spend", "orders", "revenue", "impressions", "clicks",
                "roas", "cpa", "cost_per_order", "cpc", "cpm", "ctr",
            )
        }
    if include_account_ids:
        provider_metrics["snapchat"]["account_ids"] = [
            str(account["account_id"])
            for account in (snapchat.get("accounts") or [])
            if account.get("account_id")
        ]
    provider_metrics["snapchat"].update({
        "data_state": snap_quality.get("data_state") or "unknown_incomplete",
        "coverage_complete": snap_quality.get("coverage_complete") is True,
        "amount_complete": amount_complete,
        "amount_available": amount_available,
        "provisional": provisional_amount,
    })
    known_subtotal = round(google["known_total_sar"] + sum(
        float(value)
        for provider, value in breakdown.items()
        if provider not in {"snapchat", "google_transitional"} and value is not None
    ), 2)
    overall_available = (
        amount_available and google_quality["amount_available"]
        and tiktok_coverage["coverage_complete"] and base_cost_complete
    )
    overall_complete = (
        amount_complete and google_quality["amount_complete"]
        and tiktok_coverage["coverage_complete"] and base_cost_complete
    )
    overall_provisional = (
        overall_available and not overall_complete
        and (provisional_amount or google_quality["provisional"])
    )
    total = (
        round(known_subtotal + float(breakdown["snapchat"]), 2)
        if overall_available and breakdown["snapchat"] is not None
        else None
    )
    return {
        "total": total,
        "known_subtotal_sar": known_subtotal,
        "breakdown": breakdown,
        "history": history,
        "providers": provider_metrics,
        "tiktok_daily_known_subtotals_sar": tiktok_daily_known_subtotals_sar,
        "spend_quality": {
            "status": (
                "complete"
                if overall_complete
                else "provisional"
                if overall_provisional
                else "incomplete"
            ),
            "amount_complete": overall_complete,
            "amount_available": overall_available,
            "provisional": overall_provisional,
            "known_subtotal_sar": known_subtotal,
            "snapchat": snap_quality,
            "google": google_quality,
            "meta_tiktok_cost_coverage": base_cost_coverage,
            **({"tiktok": tiktok_coverage} if tiktok_coverage["accounts_expected"] else {}),
        },
        "bank_commissions": bank_commissions,
        "source_contract": {
            "snapchat": "unified-marketing-data-v1:snapchat-v2:riyadh-dashboard-spend",
            "meta": f"{META_FACTS}:selected_accounts:spend_native",
            "tiktok": f"{TIKTOK_FACTS}:connected_accounts:spend_native",
            "exchange_rates": "mezan_ad_account_cost_settings_v2:per_account",
            "bank_commissions": "mezan_ad_account_cost_settings_v2:per_account",
            "google": google["source_contract"],
            "excluded": ["legacy_ad_ledger", "legacy_ads_currency_settings", "daily_costs.snapchat_ads", "daily_costs.instagram_ads"],
        },
    }


async def build_dashboard_v2_unified_shadow(
    db: Any,
    user_id: str,
    *,
    from_date: date,
    to_date: date,
) -> dict[str, Any]:
    """Compare Dashboard V1 Snapchat spend with the read-only V2 contract.

    This observer is intentionally separate from ``build_mezan_v2_ads`` so a
    slow commerce attribution read can never delay the authoritative
    Dashboard response. It does not persist data and cannot make decisions or
    reach provider/accounting write paths.
    """
    try:
        legacy = await load_snapchat_dashboard_spend(
            db,
            str(user_id),
            start=from_date,
            end=to_date,
        )
        unified = await load_unified_marketing_account_report(
            db,
            str(user_id),
            provider="snapchat_ads",
            date_from=from_date,
            date_to=to_date,
            timezone_name="Asia/Riyadh",
        )
        return build_dashboard_unified_shadow(
            {
                "total_sar": legacy.get("total_sar"),
                "quality": legacy.get("quality") or {},
            },
            unified,
            period_closed=to_date < _today_riyadh(),
        )
    except Exception as exc:  # noqa: BLE001 - observer always fails closed
        return {
            "mode": "shadow",
            "provider": "snapchat_ads",
            "shadow_passed": False,
            "cutover_ready": False,
            "reason": str(type(exc).__name__)[:96],
            "decision_eligibility": {
                "eligible": False,
                "reason": "dashboard_shadow_unavailable",
            },
            "source_only": True,
            "provider_write_reached": False,
            "campaign_write_reached": False,
            "accounting_write_reached": False,
            "qoyod_write_reached": False,
        }


async def build_provider_summary(db: Any, user_id: str, provider: str) -> dict[str, Any]:
    today = _today_riyadh()
    today_s = today.isoformat()
    month_start = today.replace(day=1).isoformat()
    d30_start = (today - timedelta(days=29)).isoformat()
    if provider == "tiktok":
        # The standalone provider summary must use the same verified account/day
        # authority as the executive reader, not raw analytics or fabricated zeros.
        account_ids = await _selected_account_ids(db, user_id, provider)
        read_start = min(month_start, d30_start)
        raw_rows = await _provider_rows(
            db, user_id, provider, read_start, today_s, account_ids=account_ids
        )
        _, verified_rows = verified_tiktok_reporting_rows(
            account_ids, read_start, today_s, raw_rows
        )
        costed = await apply_mezan_v2_ad_account_costs(
            db, user_id, {"snapchat": [], "meta": [], "tiktok": verified_rows}
        )
        rows = costed["platform_rows"].get(provider, [])

        def period(start: str, end: str) -> dict[str, Any]:
            coverage, _ = verified_tiktok_reporting_rows(
                account_ids, start, end, raw_rows
            )
            coverage, period_rows = costed_tiktok_reporting_rows(
                account_ids, start, end, coverage, rows
            )
            metrics = _aggregate_provider_rows(period_rows, start, end)
            known = metrics["spend"] if coverage["covered_account_days"] else None
            complete = bool(account_ids) and coverage["coverage_complete"]
            if not complete:
                metrics = {key: None for key in metrics}
            return {
                **metrics,
                **coverage,
                "coverage_complete": complete,
                "data_state": "complete" if complete else "incomplete",
                "amount_complete": complete,
                "amount_available": complete,
                "known_subtotal_sar": known,
            }

        history = []
        for offset in range(29, -1, -1):
            day = (today - timedelta(days=offset)).isoformat()
            daily = period(day, day)
            history.append({
                "date": day,
                "spend": daily["spend"],
                "known_subtotal_sar": daily["known_subtotal_sar"],
                "amount_complete": daily["amount_complete"],
            })
        return {
            "today": {"date": today_s, **period(today_s, today_s)},
            "month": {"start": month_start, **period(month_start, today_s)},
            "last_30d": {"start": d30_start, **period(d30_start, today_s)},
            "history": history,
            "source": "mezan_v2_tiktok_native_with_account_fx",
            "cost_settings_coverage": costed.get("coverage") or {},
            "has_data": bool(rows),
            "connection_status": "ok" if account_ids else "unavailable",
            "source_only": True,
            "accounting_write_reached": False,
            "qoyod_write_reached": False,
        }

    raw_rows = await _provider_rows(db, user_id, provider, d30_start, today_s)
    costed = await apply_mezan_v2_ad_account_costs(
        db,
        user_id,
        {slug: raw_rows if slug == provider else [] for slug in ("snapchat", "meta", "tiktok")},
    )
    rows = costed["platform_rows"].get(provider, [])
    by_date = defaultdict(float)
    for row in rows:
        by_date[str(row.get("date") or "")] += _float(
            row.get("effective_spend_sar")
            if row.get("effective_spend_sar") is not None
            else row.get("spend_sar")
        )
    return {
        "today": {"date": today_s, **_aggregate_provider_rows(rows, today_s, today_s)},
        "month": {"start": month_start, **_aggregate_provider_rows(rows, month_start, today_s)},
        "last_30d": {"start": d30_start, **_aggregate_provider_rows(rows, d30_start, today_s)},
        "history": [
            {"date": (today - timedelta(days=offset)).isoformat(), "spend": round(by_date[(today - timedelta(days=offset)).isoformat()], 2)}
            for offset in range(29, -1, -1)
        ],
        "source": f"mezan_v2_{provider}_native_with_account_fx",
        "cost_settings_coverage": costed.get("coverage") or {},
        "has_data": bool(rows),
        "connection_status": "ok" if rows else "unavailable",
        "source_only": True,
        "accounting_write_reached": False,
        "qoyod_write_reached": False,
    }


async def _compute_dashboard_v2(
    db, legacy_dashboard,
    *,
    user: dict,
    from_date: str | None = None,
    to_date: str | None = None,
    payment_methods: str | None = None,
    shipping_companies: str | None = None,
    report_statuses: str | None = None,
    include_month_kpis: bool = True,
    include_product_rows: bool = True,
    include_account_results: bool = False,
    fee_context: dict | None = None,
    persist_settings: bool = True,
) -> dict[str, Any]:
    current = user  # The route/worker authorizes this explicit tenant before calculation.
    user_id = str(current["id"])
    if report_statuses is not None:
        from sold_financial_report import validate_report_statuses
        report_statuses = validate_report_statuses(report_statuses)
    report_filter = {"report_statuses": report_statuses} if report_statuses is not None else {}
    today = _today_riyadh()
    month_start = today.replace(day=1).isoformat()
    today_s = today.isoformat()
    selected_is_current_month = from_date == month_start and to_date == today_s
    # The compact executive card owns this additive contract. Default
    # dashboard callers retain their existing JSON and hydration shape.
    cost_collector = DashboardAdsCostCollector() if include_account_results else None
    cost_observer = {"cost_collector": cost_collector} if cost_collector is not None else {}
    if fee_context is not None:
        # Share accepted evidence across this calculation's selected-cohort
        # readers. Tasks and the current knowledge cutoff stay out of saved
        # bindings, tariff identity and future computations.
        fee_context = {**fee_context, "_request_fee_reads": {},
                       "evidence_as_of": datetime.now(timezone.utc)}
    settings_options = {} if persist_settings else {"persist_settings": False}
    initial_reads = [
        legacy_dashboard(
            user=current,
            from_date=from_date,
            to_date=to_date,
            payment_methods=payment_methods,
            shipping_companies=shipping_companies,
            include_legacy_analyses=False,
            allow_self_heal=False,
            **settings_options,
            **({"fee_context": fee_context} if fee_context is not None else {}),
            **report_filter,
        ),
        _filtered_orders(
            db,
            user_id,
            from_date=from_date,
            to_date=to_date,
            payment_methods=payment_methods,
            shipping_companies=shipping_companies,
            include_marketing_attribution=True,
            **settings_options,
            **({"fee_context": fee_context} if fee_context is not None else {}),
            **cost_observer,
            **report_filter,
        ),
    ]
    if include_month_kpis and not selected_is_current_month:
        initial_reads.append(_filtered_orders(
            db,
            user_id,
            from_date=month_start,
            to_date=today_s,
            **settings_options,
            payment_methods=payment_methods,
            shipping_companies=shipping_companies,
        ))
    initial_results = await _gather_dashboard_reads(*initial_reads)
    response = initial_results[0]
    source_orders = initial_results[1]
    orders, financial_cohort = split_financial_cohort(source_orders)
    month_source_orders = (
        source_orders if selected_is_current_month else initial_results[2]
    ) if include_month_kpis else None
    month_orders, month_cohort = (
        (orders, financial_cohort) if month_source_orders is source_orders
        else split_financial_cohort(month_source_orders)
    ) if month_source_orders is not None else (None, None)
    budget = CPUWorkBudget(PARSER_BUDGET_MS)
    with latency_evidence.phase("cooperative_computation_wall"):
        month_sales = (
            await summarize_orders_sar_cooperative(month_orders, checkpoint=budget.checkpoint)
            if month_orders is not None else None
        )
        if month_orders is orders:
            sales_currency = deepcopy(month_sales)
        else:
            sales_currency = await summarize_orders_sar_cooperative(orders, checkpoint=budget.checkpoint)
    month_kpis = {
        "from_date": month_start,
        "to_date": today_s,
        "total_orders": month_cohort["total_orders"],
        **{key: month_cohort[key] for key in ("financial_eligible_orders", "excluded_unpaid_orders", "review_orders")},
        "total_sales": month_sales["total_sar"],
        "accounting_currency": "SAR",
        "currency_conversion": month_sales,
    } if month_orders is not None else None
    totals = response["totals"]
    # Keep the selected source count; the guarded financial subset supplies
    # gross sales and costs. The legacy dashboard can under-report fresh
    # Salla Direct orders when payment-collection fields are still empty,
    # even though each normalized order already has a valid total_amount.
    authoritative_sales = sales_currency["total_sar"]
    previous_sales = _float(totals.get("total_sales"))
    sales_delta = (
        round(float(authoritative_sales) - previous_sales, 2)
        if authoritative_sales is not None
        else 0.0
    )
    totals["total_orders"] = financial_cohort["total_orders"]
    totals.update({key: financial_cohort[key] for key in ("financial_eligible_orders", "excluded_unpaid_orders", "review_orders")})
    totals["financial_cohort_complete"] = financial_cohort["complete"]
    totals["total_sales"] = authoritative_sales
    totals["accounting_currency"] = "SAR"
    totals["sales_currency_conversion_complete"] = sales_currency[
        "conversion_complete"
    ]
    totals["unverified_currency_orders_count"] = sales_currency[
        "unverified_orders_count"
    ]
    previous_product = _float(totals.get("total_product_cost"))
    previous_ads = _float(totals.get("total_ads_cost"))
    previous_operating = _float(totals.get("operating_expenses_total"))
    salary_total = _float(totals.get("operating_salaries_total"))
    try:
        operating_from = date.fromisoformat(from_date) if from_date else today.replace(day=1)
    except (TypeError, ValueError):
        operating_from = today.replace(day=1)
    try:
        operating_to = date.fromisoformat(to_date) if to_date else today
    except (TypeError, ValueError):
        operating_to = today
    if operating_to < operating_from:
        operating_from, operating_to = operating_to, operating_from
    product_cost, ads, recurring = await _gather_dashboard_reads(
        build_mezan_v2_product_cost_cooperative(
            db, user_id, orders,
            **cost_observer,
            **({"include_product_rows": False} if not include_product_rows else {}),
        ),
        build_mezan_v2_ads(
            db,
            user_id,
            from_date=from_date,
            to_date=to_date,
            **({"include_account_ids": True} if include_account_results else {}),
        ),
        compute_recurring_obligations_for_range(
            db, user_id, operating_from, operating_to
        ),
    )
    with latency_evidence.phase("cooperative_computation_wall"):
        ads["executive_breakdown"] = await build_salla_ads_executive_breakdown_cooperative(
            orders,
            ads,
        )
        if include_account_results:
            ads["account_results"] = await build_dashboard_ads_account_results(
                db, user_id, orders,
                snapchat_account_ids=(ads.get("providers") or {}).get("snapchat", {}).get("account_ids") or [],
                date_from=from_date, date_to=to_date,
                cost_collector=cost_collector,
            )
    recurring_total = _float(recurring.get("total"))
    operating_total = salary_total + recurring_total
    product_total = product_cost["total"]
    ads_total = ads["total"]
    ads_quality = ads.get("spend_quality") or {}
    ads_amount_available = (
        ads_total is not None
        and (
            ads_quality.get("amount_available") is True
            or ads_quality.get("amount_complete") is True
        )
    )
    ads_amount_complete = (
        ads_total is not None
        and ads_quality.get("amount_complete") is True
    )
    ads_amount_provisional = (
        ads_amount_available
        and not ads_amount_complete
        and ads_quality.get("provisional") is True
    )
    if ads_amount_available:
        totals["net_profit"] = round(
            _float(totals.get("net_profit"))
            + sales_delta
            + previous_product - product_total
            + previous_ads - float(ads_total)
            + previous_operating - operating_total,
            2,
        )
    else:
        totals["net_profit"] = None
    totals["net_sales"] = round(
        _float(totals.get("net_sales")) + sales_delta,
        2,
    )
    config = response.get("net_sales_config") or {}
    if config.get("deduct_product_costs", True):
        totals["net_sales"] = round(
            _float(totals.get("net_sales")) + previous_product - product_total,
            2,
        )
    if config.get("deduct_ads", True):
        totals["net_sales"] = (
            round(
                _float(totals.get("net_sales"))
                + previous_ads - float(ads_total),
                2,
            )
            if ads_amount_available
            else None
        )
    if config.get("deduct_operating_expenses", True):
        if totals.get("net_sales") is not None:
            totals["net_sales"] = round(
                _float(totals.get("net_sales")) + previous_operating - operating_total,
                2,
            )
    totals.update({
        "total_product_cost": product_total,
        "computed_product_cost": product_total,
        "manual_product_cost": 0.0,
        "missing_product_cost_count": product_cost["missing_products_count"],
        "incomplete_profit_orders_count": product_cost["incomplete_orders_count"],
        "no_products_orders_count": product_cost["no_products_orders_count"],
        "excel_no_products_count": 0,
        "total_ads_cost": ads_total,
        "daily_ads_total": ads_total,
        "ads_spend_data_complete": ads_amount_complete,
        "ads_spend_amount_available": ads_amount_available,
        "ads_spend_provisional": ads_amount_provisional,
        "daily_products_total": product_total,
        "daily_costs_total": (
            round(product_total + float(ads_total), 2)
            if ads_amount_available
            else None
        ),
        "daily_expenses_total": product_total,
        "operating_expenses_total": round(operating_total, 2),
        "operating_rentals_total": recurring["rentals_total"],
        "operating_utilities_total": recurring["utilities_total"],
        "operating_renewals_total": recurring["renewals_total"],
        "operating_recurring_total": recurring["total"],
        "operating_recurring_by_type": recurring["by_type"],
        "operating_prepaid_total": 0.0,
        "operating_prepaid_by_type": {},
        "operating_daily_other_total": 0.0,
        "overall_roas": (
            round(_float(totals.get("total_sales")) / float(ads_total), 2)
            if ads_amount_available and float(ads_total) > 0
            else None
        ),
        "avg_cost_per_order": (
            round(float(ads_total) / int(totals.get("total_orders") or 0), 2)
            if ads_amount_available
            and float(ads_total) > 0
            and int(totals.get("total_orders") or 0) > 0
            else None
        ),
        "tiktok_spend": ads["providers"]["tiktok"]["spend"],
        "tiktok_purchases": ads["providers"]["tiktok"]["orders"],
        "tiktok_revenue": ads["providers"]["tiktok"]["revenue"],
        "tiktok_roas": ads["providers"]["tiktok"]["roas"],
        "meta_spend": ads["providers"]["meta"]["spend"],
        "meta_purchases": ads["providers"]["meta"]["orders"],
        "meta_revenue": ads["providers"]["meta"]["revenue"],
        "meta_roas": ads["providers"]["meta"]["roas"],
        "legacy_analyses_count": 0,
        "analyses_count": 0,
    })
    bank = ads.get("bank_commissions") or {}
    if bank_commission_amount_available(bank):
        merge_ad_bank_fees_into_dashboard(response, ads)
    else:
        recognized = bank.get("recognized_commissions")
        if recognized:
            merge_ad_bank_fees_into_dashboard(response, {"bank_commissions": recognized})
        # A missing advertising observation cannot erase merchant payment fees.
        totals["ad_bank_commission_fees"] = None
        totals.setdefault("total_payment_fees", None)
    totals["product_cost_complete"] = (
        product_cost["missing_all_cost_products_count"] == 0
        and product_cost["no_products_orders_count"] == 0
    )
    if not totals["product_cost_complete"]:
        totals["net_profit"] = None
        if config.get("deduct_product_costs", True):
            totals["net_sales"] = None
    response.update({
        "recent_analyses": [],
        "product_cost_v2": product_cost,
        "ads_v2": ads,
        **({"month_kpis": month_kpis} if include_month_kpis else {}),
        "currency_conversion": sales_currency,
        "financial_cohort": financial_cohort,
        "dashboard_source": "mezan_v2",
        "source_contract": {
            "orders_sales_payment_methods": "unified_orders.total_amount_sar:salla_order_fx",
            "product_cost": product_cost["source_contract"],
            "advertising": ads["source_contract"],
            "employee_salaries": "mezan_employee_salary_contracts_v2",
            "recurring_obligations": "operating_recurring_obligations_v2",
            "shipping_partners": "legacy_shipping_cost_ssot",
            "payment_gateway_fees": (response.get("payment_fee_authority", {}).get("basis") or PAYMENT_FEE_BASIS) + " + mezan_ad_account_cost_settings_v2",
        },
        "source_only": True,
        "accounting_write_reached": False,
        "qoyod_write_reached": False,
    })
    if not sales_currency["conversion_complete"]:
        # Do not turn an unverified GCC amount into zero or a fake SAR
        # result anywhere in the executive accounting surface.
        for field in (
            "total_sales",
            "net_sales",
            "net_profit",
            "overall_roas",
            "total_payment_fees",
        ):
            totals[field] = None
    response["recurring_obligations_v2"] = recurring
    if not financial_cohort["complete"]:
        totals["net_profit"] = None
    response = enforce_dashboard_fee_completeness(response)
    # The merchant-payment authority does not certify ad-bank fees or FX.
    # Keep its existing flag intact for merchant-only consumers, and expose
    # separate completeness for the final combined amount after all gates.
    totals["total_payment_fees_complete"] = (
        totals.get("payment_fees_complete") is not False
        and totals.get("total_payment_fees") is not None
        and totals.get("ad_bank_commission_fees") is not None
    )
    return response



def make_dashboard_v2_router(
    db: Any,
    current_user: Callable[..., Any],
    legacy_dashboard: Callable[..., Any],
    require_owner: Callable[[dict[str, Any]], Any],
) -> APIRouter:
    router = APIRouter(tags=["Mezan Dashboard V2"])
    snapshots = DashboardSnapshotCache()

    def owner(user: dict[str, Any]) -> dict[str, Any]:
        scope = user.get("_web_workspace_read")
        if scope and scope[0] in {"home.dashboard", "home.summary", "home.charts", "products.sold"}:
            # Dashboard queries take a tenant id. No privileged role or account data is lent.
            return {"id": scope[1]}
        require_owner(user)
        return user

    @router.get("/dashboard-v2/chart-orders")
    async def dashboard_v2_chart_orders(
        from_date: str,
        to_date: str,
        payment_methods: str | None = None,
        shipping_companies: str | None = None,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        current = owner(user)
        try:
            start = date.fromisoformat(from_date)
            end = date.fromisoformat(to_date)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="invalid_date_range") from exc
        if end < start or (end - start).days > 90:
            raise HTTPException(status_code=400, detail="invalid_date_range")

        orders = await _filtered_orders(
            db,
            str(current["id"]),
            from_date=from_date,
            to_date=to_date,
            payment_methods=payment_methods,
            shipping_companies=shipping_companies,
        )
        _, financial_cohort = split_financial_cohort(orders)
        hourly = start == end
        if hourly:
            rows = [
                {
                    "key": f"{hour:02d}:00",
                    "label": f"{hour:02d}:00",
                    "hour_index": hour,
                    "sales": 0.0,
                    "orders": 0,
                }
                for hour in range(24)
            ]
            row_map = {row["hour_index"]: row for row in rows}
        else:
            rows = []
            cursor = start
            while cursor <= end:
                day_key = cursor.isoformat()
                rows.append({
                    "key": day_key,
                    "label": day_key,
                    "date": day_key,
                    "sales": 0.0,
                    "orders": 0,
                })
                cursor += timedelta(days=1)
            row_map = {row["date"]: row for row in rows}

        imprecise_timestamps = 0
        unverified_currency_orders: list[str] = []
        for order in orders:
            raw = order.get("created_at") or order.get("order_date_raw") or order.get("order_date")
            parsed: datetime | None = None
            if isinstance(raw, datetime):
                parsed = raw
            elif isinstance(raw, date):
                parsed = datetime.combine(raw, datetime.min.time())
                imprecise_timestamps += 1
            elif raw:
                text_value = str(raw).strip()
                try:
                    parsed = datetime.fromisoformat(text_value.replace("Z", "+00:00"))
                    if len(text_value) <= 10:
                        imprecise_timestamps += 1
                except ValueError:
                    try:
                        parsed = datetime.combine(date.fromisoformat(text_value[:10]), datetime.min.time())
                        imprecise_timestamps += 1
                    except ValueError:
                        parsed = None
            if parsed is None:
                imprecise_timestamps += 1
                continue
            parsed = parsed.replace(tzinfo=RIYADH_TZ) if parsed.tzinfo is None else parsed.astimezone(RIYADH_TZ)
            bucket = row_map.get(parsed.hour if hourly else parsed.date().isoformat())
            if bucket is None:
                continue
            bucket["orders"] += 1
            eligibility = order.get(ELIGIBILITY_FIELD) or {}
            if (eligibility.get("eligible") is False and eligibility.get("history_checked") is True
                    and eligibility.get("review_required") is not True):
                continue
            sales_sar = order_total_sar(order)
            if sales_sar is None:
                bucket["currency_conversion_complete"] = False
                unverified_currency_orders.append(
                    str(order.get("order_number") or "unknown")
                )
            else:
                bucket["sales"] = round(_float(bucket["sales"]) + sales_sar, 2)

        for row in rows:
            if row.pop("currency_conversion_complete", True) is False:
                row["known_sales_sar"] = row["sales"]
                row["sales"] = None

        return {
            "from_date": from_date,
            "to_date": to_date,
            "timezone": "Asia/Riyadh",
            "granularity": "hour" if hourly else "day",
            "series": rows,
            "financial_cohort": financial_cohort,
            "summary": {
                "sales": (
                    round(sum(_float(row["sales"]) for row in rows), 2)
                    if not unverified_currency_orders
                    else None
                ),
                "known_sales_sar": round(
                    sum(
                        _float(row.get("known_sales_sar", row.get("sales")))
                        for row in rows
                    ),
                    2,
                ),
                "orders": sum(int(row["orders"]) for row in rows),
            },
            "data_quality": {
                "orders_without_precise_time": imprecise_timestamps,
                "hourly_precision_complete": imprecise_timestamps == 0,
                "sales_currency_conversion_complete": not unverified_currency_orders,
                "unverified_currency_orders": len(unverified_currency_orders),
                "unverified_currency_order_numbers": unverified_currency_orders[:100],
                "unknown_is_zero": False,
            },
            "source_only": True,
            "accounting_write_reached": False,
            "qoyod_write_reached": False,
        }


    @router.get("/dashboard-v2")
    @_heavy_dashboard_stage("dashboard_v2_summary")
    async def dashboard_v2(
        from_date: str | None = None,
        to_date: str | None = None,
        payment_methods: str | None = None,
        shipping_companies: str | None = None,
        report_statuses: str | None = None,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        report = await _compute_dashboard_v2(
            db, legacy_dashboard, user=owner(user), from_date=from_date, to_date=to_date,
            payment_methods=payment_methods, shipping_companies=shipping_companies,
            report_statuses=report_statuses,
        )
        scope = user.get("_web_workspace_read")
        if scope and scope[0] == "home.charts":
            totals = report.get("totals") or {}
            keys = ("total_product_cost", "total_operating_expenses", "total_operating_cost", "total_expenses")
            return {"totals": {key: totals[key] for key in keys if key in totals}}
        return report

    async def card_snapshot(
        section: str, *, user: dict, from_date: str | None, to_date: str | None,
        payment_methods: str | None, shipping_companies: str | None,
        report_statuses: str | None, refresh: bool, demand_mode=False, request=None,
    ) -> dict[str, Any]:
        from dashboard_card_builder import CARD_TTLS, prepare_dashboard_card, build_dashboard_card, check_commission_revision
        current = owner(user)
        binding = await prepare_dashboard_card(
            db, owner_id=current["id"], section=section, from_date=from_date, to_date=to_date,
            payment_methods=payment_methods, shipping_companies=shipping_companies, report_statuses=report_statuses,
        )
        if demand_mode:
            from dashboard_card_read_models import demand_response
            return await demand_response(
                db, user=user, section=section, binding=binding,
                consumer_id=request.headers.get("X-Mezan-Read-Consumer"),
                refresh=refresh and request.headers.get("X-Mezan-Read-Poll") != "1",
                retry_failed=request.headers.get("X-Mezan-Read-Poll") != "1",
            )

        @_heavy_dashboard_stage("dashboard_v2_" + section.replace("-", "_"))
        async def build():
            return await build_dashboard_card(db, legacy_dashboard, owner_id=current["id"],
                                              section=section, binding=binding, read_only=False)

        try:
            result = await snapshots.get(binding["key"], ttl_seconds=CARD_TTLS[section], build=build, refresh=refresh)
            # Warm and joined hits do not necessarily run this caller's builder.
            await check_commission_revision(db, current["id"], section, binding)
            return result
        except DashboardSnapshotBusy as exc:
            raise HTTPException(status_code=503, detail={
                "code": "resource_pressure", "retryable": True, "data_complete": False,
            }) from exc
        except DashboardSnapshotTimeout as exc:
            raise HTTPException(status_code=504, detail={
                "code": "dashboard_snapshot_timeout", "retryable": True, "data_complete": False,
            }) from exc

    @router.get("/dashboard-v2/cards/top-products")
    async def top_products_card(
        request: Request,
        from_date: str | None = None,
        to_date: str | None = None,
        payment_methods: str | None = None,
        shipping_companies: str | None = None,
        report_statuses: str | None = None,
        refresh: bool = False,
        demand: bool = False,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        return await card_snapshot(
            "top-products", user=user, from_date=from_date, to_date=to_date,
            payment_methods=payment_methods, shipping_companies=shipping_companies,
            report_statuses=report_statuses, refresh=refresh, demand_mode=demand, request=request,
        )

    @router.get("/dashboard-v2/cards/period-summary")
    async def period_summary_card(
        request: Request,
        from_date: str | None = None,
        to_date: str | None = None,
        payment_methods: str | None = None,
        shipping_companies: str | None = None,
        report_statuses: str | None = None,
        refresh: bool = False,
        demand: bool = False,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        return await card_snapshot(
            "period-summary", user=user, from_date=from_date, to_date=to_date,
            payment_methods=payment_methods, shipping_companies=shipping_companies,
            report_statuses=report_statuses, refresh=refresh, demand_mode=demand, request=request,
        )

    @router.get("/dashboard-v2/cards/executive")
    async def executive_card(
        request: Request,
        from_date: str | None = None,
        to_date: str | None = None,
        payment_methods: str | None = None,
        shipping_companies: str | None = None,
        report_statuses: str | None = None,
        refresh: bool = False,
        demand: bool = False,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        return await card_snapshot(
            "executive", user=user, from_date=from_date, to_date=to_date,
            payment_methods=payment_methods, shipping_companies=shipping_companies,
            report_statuses=report_statuses, refresh=refresh, demand_mode=demand, request=request,
        )

    @router.delete("/dashboard-v2/read-demand/{key}")
    async def release_dashboard_demand(key: str, consumer_id: str, user: dict = Depends(current_user)):
        from read_demand_actor import release_current
        return await release_current(db, user, key, consumer_id)

    @router.get("/dashboard-v2/unified-marketing-shadow")
    async def unified_marketing_shadow(
        from_date: str | None = Query(default=None),
        to_date: str | None = Query(default=None),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        current = owner(user)
        today = _today_riyadh()
        try:
            start = date.fromisoformat(from_date or today.isoformat())
            end = date.fromisoformat(to_date or from_date or today.isoformat())
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="invalid_date_range") from exc
        if end < start or (end - start).days + 1 > 90:
            raise HTTPException(status_code=422, detail="invalid_date_range")
        return await build_dashboard_v2_unified_shadow(
            db,
            str(current["id"]),
            from_date=start,
            to_date=end,
        )

    @router.get("/dashboard-v2/abandoned-carts/recent")
    @_heavy_dashboard_stage("abandoned_carts_reconciliation_list")
    async def recent_abandoned_carts(
        from_date: str | None = None,
        to_date: str | None = None,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        """Date-scoped cart totals plus active cart rows for the dashboard rail."""
        current = owner(user)
        today_s = _today_riyadh().isoformat()
        start = from_date or today_s
        end = to_date or start
        if end < start:
            start, end = end, start
        live_sync: dict[str, Any] = {
            "attempted": False,
            "reason": "historical_period",
        }
        if user.get("_web_workspace_read"):
            live_sync = {"attempted": False, "reason": "employee_snapshot_read"}
        elif end >= today_s:
            try:
                live_sync = await asyncio.wait_for(
                    reconcile_recent_abandoned_carts(
                        db,
                        str(current["id"]),
                        call_provider=call_salla,
                    ),
                    timeout=12,
                )
            except AbandonedCartScopeError:
                live_sync = {"attempted": False, "reason": "scope_not_granted"}
            except asyncio.TimeoutError:
                live_sync = {"attempted": True, "reason": "provider_timeout"}
            except SallaError as exc:
                live_sync = {
                    "attempted": True,
                    "reason": "provider_error",
                    "status_code": int(getattr(exc, "status_code", 0) or 0),
                }
            except Exception as exc:  # noqa: BLE001 - keep dashboard readable
                log.warning(
                    "abandoned_cart_live_reconcile_failed user_id=%s error_type=%s",
                    str(current["id"]),
                    type(exc).__name__,
                )
                live_sync = {"attempted": True, "reason": "unexpected_error"}
        all_rows = await _to_list(
            db.salla_abandoned_carts_v1.find(
                {"user_id": str(current["id"])},
                {
                    "_id": 0,
                    "cart_id": 1,
                    "currency": 1,
                    "total": 1,
                    "items": 1,
                    "customer_identity_id": 1,
                    "purchased": 1,
                    "cart_created_at": 1,
                    "cart_updated_at": 1,
                    "first_seen_at": 1,
                    "last_received_at": 1,
                    "created_at": 1,
                    "updated_at": 1,
                },
            ),
            100000,
        )
        rows, abandoned_count, recovered_count = select_abandoned_carts_for_period(
            all_rows,
            start=start,
            end=end,
        )
        identity_ids = sorted({
            str(row.get("customer_identity_id"))
            for row in rows
            if row.get("customer_identity_id")
        })
        customer_names: dict[str, str] = {}
        if identity_ids:
            identities = await _to_list(
                db[CUSTOMER_IDENTITY_COLLECTION].find(
                    {
                        "user_id": str(current["id"]),
                        "customer_identity_id": {"$in": identity_ids},
                    },
                    {"_id": 0, "customer_identity_id": 1, "private_profile_ciphertext": 1},
                ),
                len(identity_ids),
            )
            for identity in identities:
                try:
                    profile = decrypt_private_payload(identity.get("private_profile_ciphertext"))
                except (RuntimeError, ValueError, TypeError):
                    profile = {}
                name = str(
                    profile.get("name")
                    or " ".join(filter(None, [profile.get("first_name"), profile.get("last_name")]))
                ).strip()
                if name:
                    customer_names[str(identity.get("customer_identity_id"))] = name[:160]

        product_ids = sorted({
            str(item.get("product_id"))
            for row in rows
            for item in (row.get("items") or [])
            if isinstance(item, dict) and item.get("product_id")
        })
        product_images: dict[str, str] = {}
        if product_ids:
            product_id_values: list[Any] = list(product_ids)
            product_id_values.extend(
                int(product_id) for product_id in product_ids if product_id.isdigit()
            )
            products = await _to_list(
                db[PRODUCTS].find(
                    {
                        "user_id": str(current["id"]),
                        "salla_product_id": {"$in": product_id_values},
                    },
                    {"_id": 0, "salla_product_id": 1, "main_image": 1},
                ),
                len(product_ids),
            )
            product_images = {
                str(product.get("salla_product_id")): str(product.get("main_image") or "")
                for product in products
                if product.get("main_image")
            }

        for row in rows:
            row["activity_at"] = _cart_activity_iso(row)
            row["customer_name"] = customer_names.get(
                str(row.get("customer_identity_id") or ""),
                "عميل سلة",
            )
            row.pop("customer_identity_id", None)
            for item in row.get("items") or []:
                if isinstance(item, dict) and not item.get("image_url"):
                    item["image_url"] = product_images.get(str(item.get("product_id") or ""), "")
        return {
            "items": rows,
            "count": len(rows),
            "abandoned_count": abandoned_count,
            "recovered_count": recovered_count,
            "period": {"from": start, "to": end},
            "showing_latest_active_fallback": False,
            "live_sync": live_sync,
            "live": True,
        }

    @router.get("/dashboard-v2/product-cost-summary")
    @_heavy_dashboard_stage("product_cost_summary")
    async def product_cost_summary(user: dict = Depends(current_user)) -> dict[str, Any]:
        current = owner(user)
        user_id = str(current["id"])
        today = _today_riyadh()
        month_start = today.replace(day=1).isoformat()
        today_s = today.isoformat()
        month_orders = await _filtered_orders(
            db, user_id, from_date=month_start, to_date=today_s,
            payment_methods=None, shipping_companies=None,
        )
        month_orders, financial_cohort = split_financial_cohort(month_orders)
        month = await build_mezan_v2_product_cost(db, user_id, month_orders)
        today_cost = await build_mezan_v2_product_cost(
            db,
            user_id,
            [order for order in month_orders if str(order.get("order_date") or "")[:10] == today_s],
        )
        return {
            "today_total": today_cost["total"],
            "month_total": month["total"],
            "linked_products_count": month["linked_products_count"],
            "missing_products_count": month["missing_products_count"],
            "missing_all_cost_products_count": month["missing_all_cost_products_count"],
            "salla_fallback_products_count": month["salla_fallback_products_count"],
            "missing_products": month["missing_products"],
            "period": {"from": month_start, "to": today_s},
            "breakdown": month["breakdown"],
            "source_contract": month["source_contract"],
            "source_only": True,
            "financial_cohort": financial_cohort,
        }

    @router.get("/dashboard-v2/product-promotion-estimates")
    @_heavy_dashboard_stage("product_promotion_estimates")
    async def product_promotion_estimates(
        from_date: str = Query(..., max_length=10),
        to_date: str = Query(..., max_length=10),
        product_id: str = Query(..., min_length=1, max_length=160),
        platform: str = Query(..., max_length=20),
        account_id: str = Query(..., min_length=1, max_length=160),
        statuses: str = Query("default", max_length=160),
        report_scope: str = Query("sold", max_length=20),
        payment_methods: str | None = Query(None, max_length=2000),
        shipping_companies: str | None = Query(None, max_length=2000),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        current = owner(user)
        from sold_financial_report import validate_report_statuses
        selected = validate_report_statuses(statuses)
        try:
            first, last = date.fromisoformat(from_date), date.fromisoformat(to_date)
        except ValueError as exc:
            raise HTTPException(422, "تاريخ غير صالح") from exc
        if first.isoformat() != from_date or last.isoformat() != to_date or first > last:
            raise HTTPException(422, "نطاق التاريخ غير صالح")
        if platform not in {"snapchat", "tiktok", "meta", "google"} or report_scope not in {"sold", "dashboard"}:
            raise HTTPException(422, "مصدر التقرير غير صالح")
        from product_promotion_estimates import build_product_promotion_estimates
        try:
            return await asyncio.wait_for(build_product_promotion_estimates(
                db, str(current["id"]), from_date=from_date, to_date=to_date,
                product_id=product_id, platform=platform, account_id=account_id,
                statuses=selected, report_scope=report_scope,
                payment_methods=payment_methods, shipping_companies=shipping_companies,
            ), timeout=15)
        except asyncio.TimeoutError as exc:
            raise HTTPException(503, detail={"code": "promotion_estimate_timeout", "data_complete": False}) from exc

    @router.get("/dashboard-v2/sold-products")
    @_heavy_dashboard_stage("sold_products_report")
    async def sold_products_report(
        from_date: str = Query(...),
        to_date: str = Query(...),
        statuses: str = Query("default"),
        refresh_costs: bool = Query(False),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        current = owner(user)
        try:
            first, last = date.fromisoformat(from_date), date.fromisoformat(to_date)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="تاريخ غير صالح") from exc
        if first.isoformat() != from_date or last.isoformat() != to_date or first > last:
            raise HTTPException(status_code=422, detail="نطاق التاريخ غير صالح")
        selected = [part.strip() for part in statuses.split(",")]
        if (not selected or any(not part for part in selected)
                or ("default" in selected and selected != ["default"])
                or any(part != "default" and part not in SELECTABLE_STATUSES for part in selected)):
            raise HTTPException(status_code=422, detail="حالة طلب غير مدعومة")
        uid = str(current["id"])
        settings = await ensure_user_settings(db, uid)
        query: dict[str, Any] = {
            "user_id": uid, "order_date": {"$gte": from_date, "$lte": to_date},
        }
        if settings.get("hide_inferred_date_orders"):
            query["order_date_inferred"] = {"$ne": True}
        from report_option_recovery import SALLA_REPORT_OPTION_PROJECTION, attach_report_option_evidence_cooperative
        orders = await db.unified_orders.find(
            query, {**SALLA_REPORT_OPTION_PROJECTION, "products": 1, "order_status": 1, "order_status_slug": 1},
        ).to_list(length=100000)
        orders = [order for order in orders if order_matches_status(
            order, selected, settings.get("report_included_statuses") or [],
        )]
        await attach_report_option_evidence_cooperative(
            orders, orders, checkpoint=CPUWorkBudget(PARSER_BUDGET_MS).checkpoint)
        for order in orders:
            order.pop("raw_by_source", None)
        rows = await load_sold_products(db, uid, orders)
        return {
            "range": {"from_date": from_date, "to_date": to_date, "statuses": selected},
            "items": rows, "count": len(rows),
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "complete_count": sum(row["cost_status"] == "complete" for row in rows),
            "incomplete_count": sum(row["cost_status"] != "complete" for row in rows),
            "totals": summarize(rows),
            "source": "unified_orders.quantity + received_supplier_invoice_cost_and_current_unreceived_cost_with_preserved_bundle_and_correction_authority",
        }

    @router.get("/dashboard-v2/tiktok-accounts-reporting-summary")
    async def tiktok_accounts_reporting_summary(
        from_date: str | None = Query(default=None),
        to_date: str | None = Query(default=None),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        # Source-only information in Operational Balances. The approved
        # financial posting engine remains the sole accounting authority.
        current = owner(user)
        user_id = str(current["id"])
        today = _today_riyadh()
        start = from_date or today.replace(day=1).isoformat()
        end = to_date or today.isoformat()
        try:
            first, last = date.fromisoformat(start), date.fromisoformat(end)
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=422, detail="invalid_date_range") from exc
        if first > last or (last - first).days > 30:
            raise HTTPException(status_code=422, detail="invalid_date_range")
        account_rows = await _to_list(
            db.mezan_integration_accounts_v2.find(
                {
                    "user_id": user_id,
                    "provider": TIKTOK_PROVIDER_ID,
                    "connection_status": "connected",
                    "connection_provenance": "api_connection",
                },
                {
                    "_id": 0, "ad_account_id": 1, "external_account_id": 1,
                    "mezan_integration_account_id": 1, "display_name": 1,
                    "currency": 1, "timezone": 1, "last_sync_at": 1,
                },
            ),
            201,
        )
        if len(account_rows) > 200:
            raise HTTPException(status_code=409, detail="tiktok_reporting_account_limit_exceeded")
        facts = await _provider_rows(db, user_id, "tiktok", start, end)
        # Use the same per-account FX settings as the executive dashboard.
        costed = await apply_mezan_v2_ad_account_costs(
            db, user_id, {"snapchat": [], "meta": [], "tiktok": facts}
        )
        dashboard_basis_facts = costed["platform_rows"]["tiktok"]
        bindings = await _to_list(
            db.mz2_ad_account_bindings_v2.find(
                {"user_id": user_id, "platform": "tiktok"},
                {"_id": 0, "platform": 1, "integration_account_id": 1,
                 "platform_account_id": 1, "confirmed_by": 1, "confirmed_at": 1,
                 "funding_mode": 1, "status": 1},
            ),
            301,
        )
        if len(bindings) > 300:
            raise HTTPException(status_code=409, detail="tiktok_reporting_binding_limit_exceeded")
        # Wallet-first funding lives in the independent operational state,
        # not always in mz2_ad_account_bindings_v2. Use the exact same source
        # projection as the real operational balance engine; this is read-only.
        from operational_balance_store import read as read_operational_state
        from operational_tiktok_reporting import project_tiktok_reporting_bindings
        state = await read_operational_state(db, user_id)
        try:
            funding_bindings, conflicts = project_tiktok_reporting_bindings(
                account_rows, state, user_id, bindings
            )
        except (ValueError, KeyError, TypeError):
            raise HTTPException(
                status_code=409, detail="tiktok_operational_funding_setup_incomplete"
            ) from None
        result = build_tiktok_reported_account_rows(
            account_rows, dashboard_basis_facts, funding_bindings, start, end,
            binding_conflicts=conflicts,
            cost_settings_coverage={
                **(costed.get("coverage") or {}),
                "configuration_read_complete": costed.get("configuration_read_complete") is True,
            },
        )
        result["financial_binding_conflicts"] = len(conflicts)
        return result

    @router.get("/dashboard-v2/snapchat-accounts-summary")
    async def snapchat_accounts_summary(user: dict = Depends(current_user)) -> dict[str, Any]:
        current = owner(user)
        user_id = str(current["id"])
        today = _today_riyadh()
        start = today.replace(day=1).isoformat()
        end = today.isoformat()
        raw_rows = await _provider_rows(db, user_id, "snapchat", start, end)
        costed = await apply_mezan_v2_ad_account_costs(
            db,
            user_id,
            {"snapchat": raw_rows, "meta": [], "tiktok": []},
        )
        rows = costed["platform_rows"].get("snapchat", [])
        accounts_meta = await _to_list(
            db.mezan_integration_accounts_v2.find(
                {
                    "user_id": user_id,
                    "provider": SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                    "connection_provenance": "api_connection",
                    "mezan_selected": True,
                },
                {
                    "_id": 0,
                    "ad_account_id": 1,
                    "external_account_id": 1,
                    "display_name": 1,
                    "currency": 1,
                    "timezone": 1,
                },
            ),
            100,
        )
        accounts = _build_snapchat_account_summaries(
            rows,
            accounts_meta,
            month_start=start,
            today=end,
        )
        return {
            "month_start": start,
            "today": end,
            "accounts": accounts,
            "source": SNAP_FACTS,
            "source_contract": {
                "grain": "one independent card per selected Snapchat ad account",
                "identity": "ad_account_id",
                "metrics": "provider native spend multiplied by Mezan 2 account exchange rate",
                "bank_commissions": "reported separately under payment fees",
                "cross_account_allocation": False,
            },
            "source_only": True,
        }

    @router.get("/dashboard-v2/{provider}-summary")
    async def provider_summary(
        provider: str,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        current = owner(user)
        if provider not in {"snapchat", "meta", "tiktok"}:
            return {"today": {}, "month": {}, "last_30d": {}, "history": [], "has_data": False}
        return await build_provider_summary(db, str(current["id"]), provider)

    @router.get("/dashboard-v2/ads-cost-breakdown")
    async def ads_cost_breakdown(
        from_date: str | None = Query(default=None),
        to_date: str | None = Query(default=None),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        current = owner(user)
        ads = await build_mezan_v2_ads(
            db, str(current["id"]), from_date=from_date, to_date=to_date,
        )
        items = [
            {
                "id": provider,
                "date": f"{from_date or _today_riyadh().isoformat()} → {to_date or from_date or _today_riyadh().isoformat()}",
                "ad_account_name": "حسابات ميزان 2 المحددة",
                "ad_provider": provider.replace("_transitional", ""),
                "amount": amount,
                "covered_from_balance": 0,
                "created_debt": 0,
                "source": ads["source_contract"].get(provider.replace("_transitional", ""), "mezan_v2"),
                "description": "قراءة فقط من مصدر لوحة ميزان 2",
            }
            for provider, amount in ads["breakdown"].items()
            if isinstance(amount, (int, float)) and not isinstance(amount, bool) and amount > 0
        ]
        return {
            "total_amount": ads["total"],
            "total_entries": len(items),
            "items": items,
            "by_provider": {
                key.replace("_transitional", ""): value
                for key, value in ads["breakdown"].items()
                if isinstance(value, (int, float))
                and not isinstance(value, bool)
                and value > 0
            },
            "spend_quality": ads.get("spend_quality") or {},
            "by_account": {},
            "source_only": True,
        }

    return router


__all__ = [
    "build_dashboard_v2_unified_shadow",
    "build_mezan_v2_ads",
    "build_mezan_v2_product_cost",
    "calculate_mezan_v2_line_cost",
    "make_dashboard_v2_router",
]
