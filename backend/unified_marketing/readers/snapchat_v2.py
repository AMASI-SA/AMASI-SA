"""Read Snapchat V2 through the provider-neutral marketing contract."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any
from math import isfinite
from zoneinfo import ZoneInfo

from snapchat_v2.accounts import get_selected_account, resolve_account, list_enabled_accounts
from snapchat_v2.entities import list_entities
from snapchat_v2.projections import (
    RIYADH_TIMEZONE,
    SNAPCHAT_DAILY_PROJECTIONS_COLLECTION,
    list_daily_projections,
)
from snapchat_v2.reconciliation import (
    calculate_cost_components,
    list_reconciliation,
)
from snapchat_v2.salla_outcomes import load_salla_campaign_outcomes
from snapchat_v2.sync_runs import SNAPCHAT_SYNC_RUNS_COLLECTION
from snapchat_v2.total_facts import SNAPCHAT_TOTAL_FACTS_COLLECTION, load_total_facts
from snapchat_v2.period_evidence import total_period_complete
from snapchat_v2.empty_hierarchy import empty_period_complete
from snapchat_v2.operational_hours import current_operational_overlay
from snapchat_v2.manual_spend import load_manual_spend_overlay
from snapchat_v2.routes import _add_sar_spend, _entity_performance_report
from unified_marketing.adapters.snapchat_v2 import build_snapchat_v2_unified_report
from unified_marketing.commerce_carts import load_abandoned_cart_outcomes
from unified_marketing.contract import CONTRACT_VERSION, UnifiedMarketingDailySeries
from unified_marketing.adapters.snapchat_v2 import adapt_snapchat_v2_row

INT_FIELDS = (
    "impressions",
    "swipes",
    "video_views",
    "view_content",
    "add_to_cart",
    "start_checkout",
    "add_billing",
    "purchases",
)
FLOAT_FIELDS = (
    "base_spend_native",
    "view_completion",
    "purchase_value_native",
)


def _today_in_timezone(timezone_name: str) -> date:
    return datetime.now(ZoneInfo(timezone_name)).date()


def _operational_now() -> datetime:
    return datetime.now(timezone.utc)


def _open_day_has_source_evidence(projection: dict[str, Any]) -> bool:
    """Return whether the open-day projection contains provider observations.

    Future/provisional placeholder hours alone are not evidence. A stored source
    fact, including a provider-confirmed zero hour, is enough to expose the
    running amount as provisional while final reconciliation remains pending.
    """
    if int(projection.get("source_fact_count") or 0) > 0:
        return True
    return any(
        hour.get("spend_native") is not None
        and str(hour.get("status") or "")
        not in {"future", "provisional_unavailable", "unknown_incomplete"}
        for hour in list(projection.get("hours") or [])
    )


def _closed_reconciliation_status(
    reconciliations: list[dict[str, Any]],
    *,
    date_from: date,
    open_day: date,
) -> str:
    closed_to = open_day - timedelta(days=1)
    if date_from > closed_to:
        return "not_required_open_day"
    return _reconciliation_status(
        reconciliations,
        date_from=date_from,
        date_to=closed_to,
    )


async def load_snapchat_v2_account_identity(
    db: Any,
    user_id: str,
    account_id: str | None = None,
) -> dict[str, Any] | None:
    account = await resolve_account(db, str(user_id), account_id)
    if not account:
        return None
    return {
        "provider": "snapchat_ads",
        "id": str(account.get("ad_account_id") or ""),
        "name": account.get("display_name") or account.get("ad_account_id"),
        "currency": str(account.get("currency") or "").upper(),
        "timezone": str(account.get("timezone") or ""),
        "last_sync_at": account.get("last_sync_at"),
    }


async def load_snapchat_v2_entity_metadata(
    db: Any,
    user_id: str,
    *,
    entity_level: str,
    entity_id: str,
    account_id: str | None = None,
) -> dict[str, Any]:
    """Return provider-neutral creative/destination metadata for one entity."""
    provider_type = {
        "campaign": "campaign",
        "ad_group": "ad_squad",
        "ad": "ad",
    }.get(str(entity_level or "").strip().lower())
    if provider_type is None:
        raise ValueError(f"unsupported_unified_marketing_entity_level:{entity_level}")
    account = await resolve_account(db, str(user_id), account_id)
    if not account:
        raise ValueError("unified_marketing_snapchat_selected_account_missing")
    clean_id = str(entity_id or "").strip()
    identity = await db["mezan_snapchat_entity_facts_v2"].find_one(
        {
            "user_id": str(user_id),
            "ad_account_id": str(account["ad_account_id"]),
            "entity_type": provider_type,
            "external_id": clean_id,
        },
        {"_id": 0},
    ) or {}
    rich = await db["mezan_snapchat_entities_v2"].find_one(
        {
            "user_id": str(user_id),
            "ad_account_id": str(account["ad_account_id"]),
            "entity_type": provider_type,
            "external_id": clean_id,
        },
        {"_id": 0},
        sort=[("updated_at", -1)],
    ) or {}
    snapshot = (
        rich.get("provider_snapshot")
        if isinstance(rich.get("provider_snapshot"), dict)
        else {}
    )
    raw = identity.get("raw") if isinstance(identity.get("raw"), dict) else {}
    web_view = (
        snapshot.get("web_view_properties")
        if isinstance(snapshot.get("web_view_properties"), dict)
        else {}
    )
    available = bool(identity or rich)
    return {
        "provider": "snapchat_ads",
        "account_id": str(account["ad_account_id"]),
        "entity_level": str(entity_level),
        "entity_id": clean_id,
        "creative_id": identity.get("creative_id")
        or rich.get("creative_id")
        or snapshot.get("creative_id"),
        "creative_type": snapshot.get("type") or snapshot.get("creative_type"),
        "media_id": snapshot.get("top_snap_media_id")
        or snapshot.get("media_id"),
        "destination_url": web_view.get("url") or raw.get("destination_url"),
        "created_at": rich.get("created_at_provider") or identity.get("created_at"),
        "updated_at": rich.get("updated_at_provider") or identity.get("updated_at"),
        "status": identity.get("status") or rich.get("status"),
        "quality": {
            "status": "complete" if available else "unavailable",
            "source": (
                "snapchat_v2_identity_plus_native_metadata_adapter"
                if rich
                else "snapchat_v2_identity"
            ),
            "read_only": True,
        },
    }


def _sum(rows: list[dict[str, Any]], field: str) -> float:
    return round(sum(float(row.get(field) or 0) for row in rows), 6)


async def _projection_financial_status(
    db: Any,
    *,
    user_id: str,
    ad_account_id: str,
    projections: list[dict[str, Any]],
) -> str:
    """Prove the selected range from the runs that produced its facts.

    A newer rolling run can legitimately be partial while the current local
    day is open. It must not downgrade an already closed historical range.
    Daily projections retain immutable source run ids for this proof.
    """
    run_ids = sorted({
        str(run_id)
        for projection in projections
        for run_id in list(projection.get("source_sync_run_ids") or [])
        if run_id
    })
    if not projections or not run_ids:
        return "partial"
    cursor = db[SNAPCHAT_SYNC_RUNS_COLLECTION].find(
        {
            "user_id": str(user_id),
            "ad_account_id": str(ad_account_id),
            "sync_run_id": {"$in": run_ids},
        },
        {"_id": 0, "sync_run_id": 1, "financial_sync_status": 1},
    )
    try:
        rows = list(await cursor.to_list(length=len(run_ids)))
    except TypeError:
        rows = list(await cursor.to_list(len(run_ids)))
    complete_ids = {
        str(row.get("sync_run_id"))
        for row in rows
        if row.get("financial_sync_status") == "complete"
    }
    return "complete" if set(run_ids).issubset(complete_ids) else "partial"


def _reconciliation_status(
    reconciliations: list[dict[str, Any]],
    *,
    date_from: date,
    date_to: date,
) -> str:
    expected_days = (date_to - date_from).days + 1
    reconciled_dates = {
        str(row.get("report_date"))
        for row in reconciliations
        if row.get("reconciled") is True
    }
    return "reconciled" if len(reconciled_dates) == expected_days else "partial"


async def load_snapchat_v2_account_report(
    db: Any,
    user_id: str,
    *,
    date_from: date,
    date_to: date,
    timezone_name: str = RIYADH_TIMEZONE,
    account_id: str | None = None,
) -> dict[str, Any]:
    account = await resolve_account(db, str(user_id), account_id)
    if not account:
        raise ValueError("unified_marketing_snapchat_selected_account_missing")
    account_id = str(account["ad_account_id"])
    projections = await list_daily_projections(
        db,
        user_id=str(user_id),
        ad_account_id=account_id,
        date_from=date_from,
        date_to=date_to,
        projection_timezone=timezone_name,
        action_report_time="conversion",
    )
    expected_days = (date_to - date_from).days + 1
    financial_status = await _projection_financial_status(
        db,
        user_id=str(user_id),
        ad_account_id=account_id,
        projections=projections,
    )
    reconciliations = await list_reconciliation(
        db,
        user_id=str(user_id),
        ad_account_id=account_id,
        date_from=date_from,
        date_to=date_to,
        action_report_time="conversion",
    )
    reconciliation_status = _reconciliation_status(
        reconciliations,
        date_from=date_from,
        date_to=date_to,
    )
    amount_complete = (
        len(projections) == expected_days
        and all(row.get("amount_complete") is True for row in projections)
    )
    sync_status = (
        "complete"
        if amount_complete
        and financial_status == "complete"
        and reconciliation_status == "reconciled"
        else "partial"
    )
    totals: dict[str, Any] = {
        "source_collection": SNAPCHAT_DAILY_PROJECTIONS_COLLECTION,
        "source_fact_count": sum(
            int(row.get("source_fact_count") or 0) for row in projections
        ),
        "performance_sync_status": sync_status,
        "amount_complete": amount_complete,
        "reconciliation_status": reconciliation_status,
        "performance_reason": (
            None
            if sync_status == "complete"
            else "riyadh_projection_financial_or_reconciliation_incomplete"
        ),
        "reach_frequency_scope": "exact_total_window_required",
    }
    for field in INT_FIELDS:
        totals[field] = int(_sum(projections, field))
    for field in FLOAT_FIELDS:
        totals[field] = _sum(projections, field)
    totals["spend_native"] = totals.pop("base_spend_native")
    totals["ctr_pct"] = (
        round((totals["swipes"] / totals["impressions"]) * 100, 6)
        if totals["impressions"] > 0
        else None
    )
    totals["roas"] = (
        round(totals["purchase_value_native"] / totals["spend_native"], 6)
        if totals["spend_native"] > 0
        else None
    )

    try:
        cost = await calculate_cost_components(
            db,
            user_id=str(user_id),
            account=account,
            spend_native=1.0,
        )
        exchange_rate = float(cost.get("exchange_rate_to_sar") or 0) or None
    except Exception:  # noqa: BLE001 - contract remains partial and read-only
        exchange_rate = None
    totals["exchange_rate_to_sar"] = exchange_rate
    totals["spend_sar"] = (
        round(totals["spend_native"] * exchange_rate, 2)
        if exchange_rate is not None and amount_complete
        else None
    )

    campaigns = await list_entities(
        db,
        user_id=str(user_id),
        ad_account_id=account_id,
        entity_type="campaign",
        active_only=False,
        limit=20_000,
    )
    identities = [
        {
            "account_id": account_id,
            "campaign_id": str(row.get("external_id") or ""),
            "campaign_name": row.get("name") or row.get("external_id"),
        }
        for row in campaigns
        if row.get("external_id")
    ]
    try:
        salla = await load_salla_campaign_outcomes(
            db,
            str(user_id),
            account_id=account_id,
            date_from=date_from,
            date_to=date_to,
            timezone_name=timezone_name,
            identities=identities,
            platform_purchases=int(totals["purchases"]),
        )
        salla_summary = dict(salla.get("summary") or {})
        salla_available = salla_summary.get("coverage_status") == "complete"
    except Exception as exc:  # noqa: BLE001
        salla_available = False
        salla = {"orders": [], "orders_total": 0, "orders_returned": 0, "truncated": False}
        salla_summary = {
            "coverage_status": "partial",
            "reason": str(type(exc).__name__)[:96],
            "platform_attributed_purchases": int(totals["purchases"]),
        }
    totals["salla_results"] = {
        "status": "complete" if salla_available else "partial",
        "orders": (
            int(salla_summary.get("campaign_matched_orders") or 0)
            if salla_available
            else None
        ),
        "sales_sar": (
            float(salla_summary.get("campaign_matched_financial_sales_sar") or 0)
            if salla_available
            else None
        ),
        "roas": None,
    }
    if (
        salla_available
        and totals["spend_sar"] is not None
        and totals["spend_sar"] > 0
    ):
        totals["salla_results"]["roas"] = round(
            totals["salla_results"]["sales_sar"] / totals["spend_sar"],
            6,
        )

    report = build_snapchat_v2_unified_report(
        account_value=account,
        period_value={
            "date_from": date_from.isoformat(),
            "date_to": date_to.isoformat(),
            "timezone": timezone_name,
            "action_report_time": "conversion",
        },
        entity_type="account",
        rows=[totals],
        totals=totals,
        sync_status=sync_status,
        orders=list(salla.get("orders") or []),
        order_summary={
            **salla_summary,
            "orders_total": int(salla.get("orders_total") or 0),
            "orders_returned": int(salla.get("orders_returned") or 0),
            "truncated": bool(salla.get("truncated")),
        },
    )
    report["decision_eligibility"] = {
        "eligible": False,
        "reason": "dashboard_shadow_not_accepted",
    }
    return report


def _management_context(
    identities: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Expose provider management metadata without leaking provider shape.

    The public contract remains provider neutral.  Budget/status metadata is
    carried beside the analytical rows because Decision Intelligence needs it
    to describe an existing entity, while all mutation code remains outside
    Unified Marketing.
    """
    output: dict[str, dict[str, Any]] = {}
    for identity in identities:
        entity_id = str(identity.get("external_id") or "").strip()
        if not entity_id:
            continue
        raw = identity.get("raw") if isinstance(identity.get("raw"), dict) else {}
        daily_micro = raw.get("daily_budget_micro")
        try:
            daily_budget_native = (
                round(float(daily_micro) / 1_000_000, 6)
                if daily_micro is not None
                else None
            )
        except (TypeError, ValueError, OverflowError):
            daily_budget_native = None
        output[entity_id] = {
            "status": identity.get("status"),
            "active": identity.get("active"),
            "campaign_id": identity.get("campaign_id"),
            "ad_group_id": identity.get("ad_squad_id"),
            "daily_budget_native": daily_budget_native,
            "currency_scope": "account_native",
            "updated_at": identity.get("updated_at"),
        }
    return output


async def load_snapchat_v2_entity_report(
    db: Any,
    user_id: str,
    *,
    entity_level: str,
    date_from: date,
    date_to: date,
    timezone_name: str,
    include_stale: bool = True,
    account_id: str | None = None,
) -> dict[str, Any]:
    """Read Campaign/Ad Group/Ad evidence through one V2 contract.

    This adapter is read-only: it uses persisted V2 identity/performance facts,
    exact campaign-level Salla attribution and abandoned-cart evidence.  Child
    rows intentionally never receive fabricated Salla outcomes.
    """
    provider_types = {
        "campaign": "campaign",
        "ad_group": "ad_squad",
        "ad": "ad",
    }
    provider_type = provider_types.get(str(entity_level or "").strip().lower())
    if provider_type is None:
        raise ValueError(f"unsupported_unified_marketing_entity_level:{entity_level}")
    account = await resolve_account(db, str(user_id), account_id)
    if not account:
        raise ValueError("unified_marketing_snapchat_selected_account_missing")
    account_id = str(account["ad_account_id"])
    performance = await _entity_performance_report(
        db,
        user_id=str(user_id),
        account=account,
        date_from=date_from,
        date_to=date_to,
        timezone_name=timezone_name,
        action_report_time="conversion",
        entity_type=provider_type,
        include_stale=include_stale,
    )
    rows = list(performance.get("rows") or [])
    totals = dict(performance.get("totals") or {})
    _, cost_coverage = await _add_sar_spend(
        db,
        user_id=str(user_id),
        account=account,
        rows=rows,
        totals=totals,
    )
    identities = await list_entities(
        db,
        user_id=str(user_id),
        ad_account_id=account_id,
        entity_type=provider_type,
        active_only=False,
        limit=20_000,
    )

    orders: list[dict[str, Any]] = []
    order_summary: dict[str, Any] = {}
    if provider_type == "campaign":
        campaign_identities = [
            {
                "account_id": account_id,
                "campaign_id": str(row.get("campaign_id") or ""),
                "campaign_name": row.get("campaign_name"),
            }
            for row in rows
            if row.get("campaign_id")
        ]
        try:
            salla = await load_salla_campaign_outcomes(
                db,
                str(user_id),
                account_id=account_id,
                date_from=date_from,
                date_to=date_to,
                timezone_name=timezone_name,
                identities=campaign_identities,
                platform_purchases=int(totals.get("purchases") or 0),
                campaign_spend_sar={
                    str(row.get("campaign_id") or ""): float(
                        row.get("spend_sar") or 0
                    )
                    for row in rows
                    if row.get("campaign_id")
                },
            )
            salla_available = True
        except Exception as exc:  # noqa: BLE001 - fail closed, never invent Salla
            salla_available = False
            salla = {
                "by_campaign": {},
                "orders": [],
                "orders_total": 0,
                "orders_returned": 0,
                "truncated": False,
                "summary": {
                    "coverage_status": "partial",
                    "reason": str(type(exc).__name__)[:96],
                    "platform_attributed_purchases": int(
                        totals.get("purchases") or 0
                    ),
                },
            }
        try:
            carts = await load_abandoned_cart_outcomes(
                db,
                str(user_id),
                provider="snapchat_ads",
                campaign_ids=[
                    str(value.get("campaign_id") or "")
                    for value in campaign_identities
                    if value.get("campaign_id")
                ],
                date_from=date_from,
                date_to=date_to,
            )
        except Exception as exc:  # noqa: BLE001
            carts = {
                "by_campaign": {},
                "coverage": {
                    "status": "partial",
                    "reason": str(type(exc).__name__)[:96],
                    "read_only": True,
                },
            }
        for row in rows:
            campaign_id = str(row.get("campaign_id") or "")
            if salla_available:
                salla_result = {
                    **dict(
                        (salla.get("by_campaign") or {}).get(
                            campaign_id,
                            {"orders": 0, "sales_sar": 0.0},
                        )
                    ),
                    "status": "complete",
                }
            else:
                salla_result = {
                    "status": "partial",
                    "orders": None,
                    "sales_sar": None,
                    "roas": None,
                }
            spend_sar = row.get("spend_sar")
            salla_result["abandoned_carts"] = (
                carts.get("by_campaign") or {}
            ).get(campaign_id)
            salla_result["roas"] = (
                round(float(salla_result.get("sales_sar") or 0) / spend_sar, 6)
                if salla_available and spend_sar and spend_sar > 0
                else None
            )
            row["salla_results"] = salla_result
        orders = list(salla.get("orders") or [])
        order_summary = {
            **dict(salla.get("summary") or {}),
            "orders_total": int(salla.get("orders_total") or 0),
            "orders_returned": int(salla.get("orders_returned") or 0),
            "truncated": bool(salla.get("truncated")),
        }

    report = build_snapchat_v2_unified_report(
        account_value=account,
        period_value={
            "date_from": date_from.isoformat(),
            "date_to": date_to.isoformat(),
            "timezone": timezone_name,
            "action_report_time": "conversion",
        },
        entity_type=provider_type,
        rows=rows,
        totals=totals,
        sync_status=str(performance.get("performance_sync_status") or "partial"),
        orders=orders,
        order_summary=order_summary,
    )
    report["empty_hierarchy_proven"] = performance.get("empty_hierarchy_proven") is True
    report["management_context"] = _management_context(identities)
    report["cost_coverage"] = cost_coverage
    report["decision_eligibility"] = {
        "eligible": False,
        "reason": "ai_shadow_not_accepted",
    }
    return report


async def load_snapchat_v2_entity_readiness_evidence(
    db: Any,
    user_id: str,
    *,
    entity_level: str,
    date_from: date,
    date_to: date,
    timezone_name: str,
    account_id: str | None = None,
) -> dict[str, Any]:
    """Return a compact, period-specific hierarchy readiness proof.

    Readiness does not build commerce-enriched entity reports. It uses the same
    bounded committed TOTAL rows as reporting and checks their producing runs,
    so a mutable ingestion refresh cannot change this proof independently.
    """
    provider_types = {
        "campaign": "campaign",
        "ad_group": "ad_squad",
        "ad": "ad",
    }
    normalized_level = str(entity_level or "").strip().lower()
    provider_type = provider_types.get(normalized_level)
    if provider_type is None:
        raise ValueError(
            f"unsupported_unified_marketing_entity_level:{entity_level}"
        )
    account = await resolve_account(db, str(user_id), account_id)
    if not account:
        raise ValueError("unified_marketing_snapchat_selected_account_missing")
    account_timezone = str(account.get("timezone") or "")
    if timezone_name != account_timezone:
        raise ValueError(
            "unified_marketing_entity_readiness_requires_account_timezone"
        )

    facts = await load_total_facts(
        db, user_id=str(user_id), ad_account_id=str(account["ad_account_id"]),
        entity_type=provider_type, date_from=date_from, date_to=date_to,
        account_timezone=account_timezone,
    )
    source_fact_count = len(facts)
    entity_ids = {row["external_id"] for row in facts}
    complete = await total_period_complete(
        db, user_id=str(user_id), account_id=str(account["ad_account_id"]),
        entity_type=provider_type, date_from=date_from, date_to=date_to,
        action_report_time="conversion", facts=facts,
    )
    empty_proven = False
    if not facts:
        empty_proven = await empty_period_complete(
            db, user_id=str(user_id), account_id=str(account["ad_account_id"]),
            currency=str(account.get("currency") or ""), timezone_name=account_timezone,
            date_from=date_from, date_to=date_to, action="conversion",
        )
        complete = empty_proven
    return {
        "contract_version": CONTRACT_VERSION,
        "provider": "snapchat_ads",
        "empty_hierarchy_proven": empty_proven,
        "entity_level": normalized_level,
        "contract_valid": True,
        "complete": complete,
        "row_count": len(entity_ids),
        "source_fact_count": source_fact_count,
        "sync_status": "complete" if complete else "partial",
        "coverage_status": "complete" if complete else "partial",
        "decision_eligibility": {
            "eligible": False,
            "reason": "ai_shadow_not_accepted",
        },
    }


async def load_snapchat_v2_entity_daily_series(
    db: Any,
    user_id: str,
    *,
    entity_level: str,
    entity_ids: list[str],
    date_from: date,
    date_to: date,
    timezone_name: str,
    account_id: str | None = None,
) -> dict[str, Any]:
    """Read exact V2 TOTAL facts as an ordered provider-neutral series."""
    provider_types = {
        "campaign": "campaign",
        "ad_group": "ad_squad",
        "ad": "ad",
    }
    normalized_level = str(entity_level or "").strip().lower()
    provider_type = provider_types.get(normalized_level)
    if provider_type is None:
        raise ValueError(f"unsupported_unified_marketing_entity_level:{entity_level}")
    ids = sorted({str(value or "").strip() for value in entity_ids if value})
    if not ids:
        raise ValueError("unified_marketing_entity_ids_required")
    if len(ids) > 500:
        raise ValueError("unified_marketing_entity_ids_limit_exceeded")
    account = await resolve_account(db, str(user_id), account_id)
    if not account:
        raise ValueError("unified_marketing_snapchat_selected_account_missing")
    account_timezone = str(account.get("timezone") or "")
    if timezone_name != account_timezone:
        raise ValueError("unified_marketing_daily_series_requires_account_timezone")
    days = (date_to - date_from).days + 1
    if days < 1 or days > 31:
        raise ValueError("unified_marketing_daily_series_range_invalid")
    all_facts = await load_total_facts(
        db, user_id=str(user_id), ad_account_id=str(account["ad_account_id"]),
        entity_type=provider_type, date_from=date_from, date_to=date_to,
        account_timezone=account_timezone,
    )
    period_complete = await total_period_complete(
        db, user_id=str(user_id), account_id=str(account["ad_account_id"]),
        entity_type=provider_type, date_from=date_from, date_to=date_to,
        action_report_time="conversion", facts=all_facts,
    )
    facts = [fact for fact in all_facts if fact["external_id"] in ids]
    try:
        cost = await calculate_cost_components(
            db,
            user_id=str(user_id),
            account=account,
            spend_native=1.0,
        )
        exchange_rate = float(cost.get("exchange_rate_to_sar") or 0) or None
    except Exception:  # noqa: BLE001
        exchange_rate = None

    rows = []
    for fact in facts:
        value = dict(fact)
        coverage = value.get("coverage") if isinstance(value.get("coverage"), dict) else {}
        sync_status = "complete" if period_complete and coverage.get("status") == "complete" else "partial"
        value.update({
            "name": value.get("external_id"),
            "source_fact_count": 1,
            "source_collection": SNAPCHAT_TOTAL_FACTS_COLLECTION,
            "performance_sync_status": sync_status,
            "spend_sar": (
                round(float(value.get("spend_native") or 0) * exchange_rate, 2)
                if exchange_rate is not None
                else None
            ),
            "ctr_pct": (
                round(
                    float(value.get("swipes") or 0)
                    / float(value.get("impressions") or 0)
                    * 100,
                    6,
                )
                if float(value.get("impressions") or 0) > 0
                else None
            ),
            "roas": (
                round(
                    float(value.get("purchase_value_native") or 0)
                    / float(value.get("spend_native") or 0),
                    6,
                )
                if float(value.get("spend_native") or 0) > 0
                else None
            ),
        })
        row = adapt_snapchat_v2_row(
            value,
            account_value=account,
            period_value={
                "date_from": str(value.get("report_date")),
                "date_to": str(value.get("report_date")),
                "timezone": account_timezone,
                "action_report_time": "conversion",
            },
            entity_type=provider_type,
            default_sync_status=sync_status,
        )
        rows.append(row)
    report = UnifiedMarketingDailySeries(
        provider="snapchat_ads",
        entity_level=normalized_level,
        account={
            "id": str(account.get("ad_account_id") or ""),
            "name": str(
                account.get("display_name") or account.get("ad_account_id") or ""
            ),
            "currency": str(account.get("currency") or "").upper(),
            "timezone": account_timezone,
        },
        period={
            "date_from": date_from.isoformat(),
            "date_to": date_to.isoformat(),
            "timezone": account_timezone,
            "action_report_time": "conversion",
        },
        rows=rows,
        source_fact_count=len(facts),
        decision_eligibility={
            "eligible": False,
            "reason": "ai_shadow_not_accepted",
        },
    )
    return report.model_dump(mode="json")


def _dashboard_bank_commissions(
    account: dict[str, Any],
    cost: dict[str, Any],
    *,
    spend_native: float,
) -> dict[str, Any]:
    base_spend_sar = round(float(cost.get("base_spend_sar") or 0), 2)
    raw_fee = cost.get("commission_sar")
    coverage = dict(cost.get("cost_coverage") or {})
    fee_complete = (
        isinstance(raw_fee, (int, float)) and not isinstance(raw_fee, bool)
        and isfinite(raw_fee) and raw_fee >= 0
        and coverage.get("complete") is True
        and coverage.get("bank_commission_complete") is not False
    )
    commission_sar = round(float(raw_fee), 2) if fee_complete else None
    applies = cost.get("apply_bank_commission") is True
    account_row = {
        "provider": "snapchat_ads",
        "provider_label": "Snapchat",
        "external_account_id": str(account.get("ad_account_id") or ""),
        "mezan_integration_account_id": account.get(
            "mezan_integration_account_id"
        ),
        "display_name": account.get("display_name")
        or account.get("ad_account_id"),
        "native_currency": cost.get("native_currency")
        or account.get("currency"),
        "exchange_rate_to_sar": cost.get("exchange_rate_to_sar"),
        "spend_native": round(float(spend_native), 6),
        "spend_sar": base_spend_sar,
        "bank_commission_pct": cost.get("bank_commission_pct"),
        "apply_bank_commission": applies,
        "configured": cost.get("cost_setting_configured") is True,
        "native_spend_complete": True,
        "source_rows": 1,
        "bank_commission_fee_sar": commission_sar,
        "bank_commission_complete": fee_complete,
        "source_mode": "mezan2_ad_account_cost_settings_v1",
        **({"recognized_commission": dict(cost["recognized_commission"])}
           if not fee_complete and isinstance(cost.get("recognized_commission"), dict) else {}),
    }
    return {
        "accounts": [account_row],
        "total_fee_sar": commission_sar,
        "fee_subject_spend_sar": (
            cost.get("fee_subject_spend_sar", base_spend_sar if applies else 0.0)
        ),
        "total_effective_spend_sar": base_spend_sar,
        "coverage": {
            **coverage,
            "complete": fee_complete,
            "bank_commission_complete": fee_complete,
            "legacy_ads_currency_settings_read": False,
            "accounting_write_reached": False,
            "qoyod_write_reached": False,
        },
    }



def _account_display_amount(value: Any) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return number if isfinite(number) and number >= 0 else None


def _account_display_observed_at(projections: list[dict[str, Any]]) -> datetime | None:
    timestamps = []
    for projection in projections:
        value = projection.get("source_latest_updated_at")
        try:
            parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else None
            if parsed is not None:
                timestamps.append(parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc))
        except (ValueError, TypeError, OverflowError):
            continue
    return max(timestamps) if timestamps else None


def _account_display_summary(account: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    source_quality = report.get("quality") or {}
    keys = ("status", "data_state", "complete", "coverage_complete", "amount_complete",
        "amount_available", "provisional", "connected", "contains_open_day", "range_ends_on_open_day",
        "reason_codes", "timezone", "source_collection", "amount_field", "fx_authority",
        "reconciliation_status", "closed_reconciliation_status", "financial_status",
        "source_sync_run_ids", "operational_observation")
    quality = {key: source_quality[key] for key in keys if key in source_quality}
    available = source_quality.get("amount_available") is True and _account_display_amount(report.get("total_sar")) is not None
    quality["amount_available"] = available
    codes = source_quality.get("reason_codes")
    quality["reason_codes"] = [code for code in codes if isinstance(code, str)][:20] if isinstance(codes, list) else []
    quality["observed_at"] = report.get("display_observed_at")
    daily = {day: _account_display_amount(value) if available else None
        for day, value in (report.get("daily_sar") or {}).items()}
    daily_state = {day: state if available else "unknown_incomplete"
        for day, state in (report.get("daily_state") or {}).items()}
    hourly = {}
    for day, points in (report.get("hourly_sar") or {}).items():
        hourly[day] = [{"date": point.get("date"), "hour_index": point.get("hour_index"),
            "hour": point.get("hour"),
            "spend_sar": _account_display_amount(point.get("spend_sar")) if available else None,
            "spend_native": _account_display_amount(point.get("spend_native")) if available else None,
            "status": point.get("status") if available or point.get("status") == "future" else "unknown_incomplete"}
            for point in points if isinstance(point, dict)]
    account_id = account.get("ad_account_id") if isinstance(account.get("ad_account_id"), str) else ""
    name = account.get("display_name")
    return {"account_id": account_id, "display_name": name if isinstance(name, str) and name.strip() else account_id,
        "currency": account.get("currency") if isinstance(account.get("currency"), str) else None,
        "timezone": account.get("timezone") if isinstance(account.get("timezone"), str) else None,
        "projection_timezone": RIYADH_TIMEZONE,
        "total_native": _account_display_amount(report.get("total_native")) if available else None,
        "total_sar": _account_display_amount(report.get("total_sar")) if available else None,
        "daily_sar": daily, "daily_state": daily_state, "hourly_sar": hourly, "quality": quality}


async def _load_snapchat_v2_single_account_dashboard_spend(
    db: Any,
    user_id: str,
    *,
    date_from: date,
    date_to: date,
    timezone_name: str = RIYADH_TIMEZONE,
    account_id: str | None = None,
) -> dict[str, Any]:
    """Return a provider-neutral Dashboard snapshot from Snapchat V2 facts.

    This is a read-only projection adapter. It never calls Snapchat and never
    reaches campaign, Salla, accounting, or Qoyod write paths.
    """
    account = await resolve_account(db, str(user_id), account_id)
    if not account:
        integration = await db["mezan_integrations_v2"].find_one(
            {"user_id": str(user_id), "provider": "snapchat_ads"},
            {"_id": 1},
        )
        disconnected = not integration
        days = [
            (date_from + timedelta(days=offset)).isoformat()
            for offset in range((date_to - date_from).days + 1)
        ]
        return {
            "rows": [],
            "daily_sar": {day: (0.0 if disconnected else None) for day in days},
            "daily_state": {
                day: ("not_connected" if disconnected else "unknown_incomplete")
                for day in days
            },
            "hourly_sar": {day: [] for day in days},
            "total_sar": 0.0 if disconnected else None,
            "bank_commissions": (
                {
                    "accounts": [],
                    "total_fee_sar": 0.0,
                    "fee_subject_spend_sar": 0.0,
                    "total_effective_spend_sar": 0.0,
                    "coverage": {"complete": True},
                }
                if disconnected
                else None
            ),
            "quality": {
                "status": "complete" if disconnected else "incomplete",
                "data_state": "not_connected" if disconnected else "unknown_incomplete",
                "coverage_complete": disconnected,
                "amount_complete": disconnected,
                "complete": disconnected,
                "amount_available": disconnected,
                "provisional": False,
                "contains_open_day": False,
                "range_ends_on_open_day": False,
                "connected": not disconnected,
                "reason_codes": [] if disconnected else ["selected_account_missing"],
                "timezone": timezone_name,
                "source_collection": SNAPCHAT_DAILY_PROJECTIONS_COLLECTION,
            },
            "source_contract": "unified-marketing-data-v1:dashboard-spend",
            "contract_version": "unified-marketing-data-v1",
            "source_only": True,
            "provider_write_reached": False,
            "campaign_write_reached": False,
            "accounting_write_reached": False,
            "qoyod_write_reached": False,
        }
    account_id = str(account["ad_account_id"])
    projections = await list_daily_projections(
        db,
        user_id=str(user_id),
        ad_account_id=account_id,
        date_from=date_from,
        date_to=date_to,
        projection_timezone=timezone_name,
        action_report_time="conversion",
    )
    expected_days = (date_to - date_from).days + 1
    financial_status = await _projection_financial_status(
        db,
        user_id=str(user_id),
        ad_account_id=account_id,
        projections=projections,
    )
    reconciliations = await list_reconciliation(
        db,
        user_id=str(user_id),
        ad_account_id=account_id,
        date_from=date_from,
        date_to=date_to,
        action_report_time="conversion",
    )
    reconciliation_status = _reconciliation_status(
        reconciliations,
        date_from=date_from,
        date_to=date_to,
    )
    projection_complete = (
        len(projections) == expected_days
        and all(row.get("amount_complete") is True for row in projections)
    )
    today = _today_in_timezone(timezone_name)
    contains_open_day = date_from <= today <= date_to
    range_ends_on_open_day = contains_open_day and date_to == today
    open_day_projection = next(
        (
            row
            for row in projections
            if str(row.get("report_date") or "") == today.isoformat()
        ),
        None,
    )
    closed_reconciliation_status = (
        _closed_reconciliation_status(
            reconciliations,
            date_from=date_from,
            open_day=today,
        )
        if range_ends_on_open_day
        else reconciliation_status
    )
    operational_overlay = None
    if (timezone_name == RIYADH_TIMEZONE and date_from == date_to == today
            and len(projections) == 1 and isinstance(open_day_projection, dict)
            and not open_day_projection.get("source_fact_count")):
        operational_overlay = await current_operational_overlay(
            db, user_id=str(user_id), account=account, projection=open_day_projection,
            reconciliations=reconciliations, now=_operational_now())
    # Only this dashboard presentation copy receives spend-only observations.
    # Native facts, closed readers, conversion metrics and close proof stay intact.
    if operational_overlay:
        projections = [{**projections[0], "base_spend_native": operational_overlay["spend_native"],
            "hours": operational_overlay["hours"]}]
    manual_overlay = None
    if timezone_name == RIYADH_TIMEZONE:
        canonical_display_ready = bool(
            projection_complete and financial_status == "complete"
            and (reconciliation_status == "reconciled"
                or (range_ends_on_open_day
                    and closed_reconciliation_status in {"reconciled", "not_required_open_day"}
                    and isinstance(open_day_projection, dict)
                    and _open_day_has_source_evidence(open_day_projection))))
        manual_overlay = await load_manual_spend_overlay(
            db, user_id=str(user_id), account=account, date_from=date_from,
            date_to=date_to, projections=projections if canonical_display_ready else [],
            now=_operational_now())
        if (manual_overlay and operational_overlay
                and operational_overlay["observed_at"] >= manual_overlay["observed_at"]):
            manual_overlay = None
        if manual_overlay:
            # A direct account spend observation belongs only to this display.
            # The stored financial projection and its close evidence are untouched.
            projections = manual_overlay["projections"]
            operational_overlay = manual_overlay
    total_native = _sum(projections, "base_spend_native")
    try:
        cost = await calculate_cost_components(
            db,
            user_id=str(user_id),
            account=account,
            spend_native=total_native,
            daily_spend=[
                (str(projection.get("report_date") or ""),
                 float(projection.get("base_spend_native") or 0))
                for projection in projections
            ],
        )
        exchange_rate = float(cost.get("exchange_rate_to_sar") or 0) or None
    except Exception:  # noqa: BLE001 - fail closed on unresolved FX
        cost = {}
        exchange_rate = None
    amount_complete = bool(
        not operational_overlay
        and projection_complete
        and financial_status == "complete"
        and reconciliation_status == "reconciled"
        and exchange_rate is not None
    )
    provisional_amount_available = bool(
        (operational_overlay and exchange_rate is not None)
        or (not amount_complete
        and range_ends_on_open_day
        and projection_complete
        and financial_status == "complete"
        and closed_reconciliation_status
        in {"reconciled", "not_required_open_day"}
        and exchange_rate is not None
        and isinstance(open_day_projection, dict)
        and _open_day_has_source_evidence(open_day_projection))
    )
    amount_available = amount_complete or provisional_amount_available

    rows: list[dict[str, Any]] = []
    daily_sar: dict[str, float | None] = {}
    daily_state: dict[str, str] = {}
    hourly_sar: dict[str, list[dict[str, Any]]] = {}
    for projection in projections:
        day = str(projection.get("report_date") or "")
        spend_native = float(projection.get("base_spend_native") or 0)
        day_known = (
            (operational_overlay is not None or projection.get("amount_complete") is True)
            and exchange_rate is not None
        )
        spend_sar = round(spend_native * exchange_rate, 2) if day_known else None
        if day_known and provisional_amount_available and day == today.isoformat():
            state = "provisional_data" if spend_native > 0 else "provisional_zero"
        else:
            state = (
                str(projection.get("data_state") or "unknown_incomplete")
                if day_known
                else "unknown_incomplete"
            )
        daily_sar[day] = spend_sar
        daily_state[day] = state
        day_hours: list[dict[str, Any]] = []
        for hour in list(projection.get("hours") or []):
            native_value = hour.get("spend_native")
            hour_spend_sar = (
                round(float(native_value) * exchange_rate, 2)
                if native_value is not None and exchange_rate is not None
                else None
            )
            day_hours.append({
                "date": day,
                "hour_index": int(hour.get("sequence") or 0),
                "hour": str(hour.get("local_hour") or ""),
                "spend_sar": hour_spend_sar,
                "spend_native": _account_display_amount(native_value),
                "status": hour.get("status"),
            })
        hourly_sar[day] = day_hours
        rows.append({
            "provider": "snapchat_ads",
            "ad_account_id": account_id,
            "date": day,
            "currency": account.get("currency"),
            "currency_native": account.get("currency"),
            "account_timezone": account.get("timezone"),
            "spend_native": round(spend_native, 6),
            "spend_sar": spend_sar,
            "effective_spend_sar": spend_sar,
            "effective_exchange_rate_to_sar": exchange_rate,
            "effective_native_currency": account.get("currency"),
            "effective_spend_source": "native_spend_x_account_rate",
            "impressions": None if operational_overlay else int(projection.get("impressions") or 0),
            "clicks": None if operational_overlay else int(projection.get("swipes") or 0),
            "purchases": None if operational_overlay else int(projection.get("purchases") or 0),
            "purchase_value_sar": (
                round(
                    float(projection.get("purchase_value_native") or 0)
                    * exchange_rate,
                    2,
                )
                if exchange_rate is not None and not operational_overlay
                else None
            ),
            "updated_at": projection.get("updated_at")
            or projection.get("generated_at"),
        })

    total_sar = (
        round(float(cost.get("base_spend_sar") or 0), 2)
        if amount_available
        else None
    )
    data_state = (
        "provisional_data"
        if provisional_amount_available and total_sar is not None and total_sar > 0
        else "provisional_zero"
        if provisional_amount_available and total_sar == 0
        else "confirmed_data"
        if total_sar is not None and total_sar > 0
        else "confirmed_zero"
        if total_sar == 0
        else "unknown_incomplete"
    )
    reasons = (
        []
        if amount_complete
        else ["manual_spend_observation_pending_reconciliation"]
        if manual_overlay and provisional_amount_available
        else ["open_riyadh_day_reconciliation_pending"]
        if provisional_amount_available
        else ["unified_projection_financial_reconciliation_or_fx_incomplete"]
    )
    if operational_overlay and provisional_amount_available:
        reasons.append("snapchat_manual_spend_observation" if manual_overlay else
            "snapchat_operational_no_activity_observed"
            if operational_overlay["data_state"] == "observed_no_activity"
            else "snapchat_operational_hour_observation")
        if manual_overlay and manual_overlay.get("stale"):
            reasons.append("snapchat_manual_spend_observation_stale")
    result = {
        "rows": rows if amount_available else [],
        "daily_sar": daily_sar,
        "daily_state": daily_state,
        "hourly_sar": hourly_sar,
        "total_sar": total_sar,
        "bank_commissions": (
            _dashboard_bank_commissions(
                account,
                cost,
                spend_native=total_native,
            )
            if amount_available
            else None
        ),
        "quality": {
            "status": (
                "complete"
                if amount_complete
                else "provisional"
                if provisional_amount_available
                else "incomplete"
            ),
            "data_state": data_state,
            "coverage_complete": amount_complete,
            "amount_complete": amount_complete,
            "complete": amount_complete,
            "amount_available": amount_available,
            "provisional": provisional_amount_available,
            "contains_open_day": contains_open_day,
            "range_ends_on_open_day": range_ends_on_open_day,
            "connected": True,
            "reason_codes": reasons,
            "timezone": timezone_name,
            "source_collection": manual_overlay["source_collection"] if manual_overlay else SNAPCHAT_DAILY_PROJECTIONS_COLLECTION,
            "amount_field": "base_spend_native",
            "fx_authority": "mezan_ad_account_cost_settings_v2",
            "reconciliation_status": "not_evaluated" if manual_overlay else reconciliation_status,
            "closed_reconciliation_status": "not_evaluated" if manual_overlay else closed_reconciliation_status,
            "financial_status": "not_evaluated" if manual_overlay else financial_status,
            "operational_observation": ({key: operational_overlay[key] for key in
                ("data_state", "source_mode", "observed_at", "sync_run_id")} if operational_overlay else None),
            "source_sync_run_ids": sorted({
                str(run_id)
                for projection in projections
                for run_id in list(projection.get("source_sync_run_ids") or [])
                if run_id
            }),
        },
        "source_contract": "unified-marketing-data-v1:dashboard-spend",
        "contract_version": "unified-marketing-data-v1",
        "source_only": True,
        "provider_write_reached": False,
        "campaign_write_reached": False,
        "accounting_write_reached": False,
        "qoyod_write_reached": False,
    }
    result["total_native"] = total_native if amount_available else None
    result["display_observed_at"] = operational_overlay["observed_at"] if operational_overlay else _account_display_observed_at(projections)
    result["account_display"] = _account_display_summary(account, result)
    return result


__all__ = [
    "load_snapchat_v2_account_report",
    "load_snapchat_v2_dashboard_spend",
]


async def load_snapchat_v2_dashboard_spend(db, user_id, *, date_from, date_to,
                                          timezone_name=RIYADH_TIMEZONE, account_id=None):
    """Sum authorized accounts in SAR over the same business-time window.

    Account views never mutate selection. Missing account evidence makes the
    portfolio incomplete; it is never silently omitted or counted as zero.
    """
    if account_id is not None:
        result = await _load_snapchat_v2_single_account_dashboard_spend(
            db, user_id, date_from=date_from, date_to=date_to,
            timezone_name=timezone_name, account_id=account_id)
        display = result.get("account_display")
        return {**result, "accounts": [display] if isinstance(display, dict) else []}
    accounts = await list_enabled_accounts(db, str(user_id))
    if not accounts:
        # Preserve the disconnected response, but do not expose a disabled
        # selected account through the historical default lookup.
        result = await _load_snapchat_v2_single_account_dashboard_spend(
            db, user_id, date_from=date_from, date_to=date_to, timezone_name=timezone_name)
        if (result.get("quality") or {}).get("connected"):
            result.update(rows=[], total_sar=None, daily_sar={}, hourly_sar={},
                          bank_commissions=None)
            result["quality"].update(complete=False, amount_available=False,
                amount_complete=False, coverage_complete=False, status="incomplete",
                reason_codes=["no_enabled_accounts"])
        result.pop("account_display", None)
        result["total_native"] = None
        result["display_observed_at"] = None
        return {**result, "accounts": []}
    reports = []
    summaries = []
    for account in accounts:
        key = str(account["ad_account_id"])
        try:
            report = await _load_snapchat_v2_single_account_dashboard_spend(
                db, user_id, date_from=date_from, date_to=date_to,
                timezone_name=timezone_name, account_id=key)
        except Exception:
            report = {"total_sar": None, "quality": {"complete": False,
                "amount_available": False, "reason_codes": ["account_evidence_unavailable"]}}
        reports.append(report)
        display = report.get("account_display")
        summaries.append(display if isinstance(display, dict) else _account_display_summary(account, report))
    if len(reports) == 1:
        return {**reports[0], "accounts": summaries}
    from .dashboard_portfolio import combine_dashboard_spend
    return combine_dashboard_spend(reports, summaries, date_from, date_to, timezone_name)
