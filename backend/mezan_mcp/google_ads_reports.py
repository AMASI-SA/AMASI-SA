"""Bounded, projected Google diagnostics. No mutation, cache or arbitrary GAQL."""
from decimal import Decimal, InvalidOperation
from datetime import date
import re

from integrations_control_center.google_ads_client import MAX_ROWS, identifier, problem
from integrations_control_center.google_ads_snapshot import snapshot
from integrations_control_center.google_ads_workspace import METRICS, compatible_read, native_metrics, period

REPORTS = {"conversion_actions", "conversion_daily", "search_terms", "pmax_search_terms"}
ACTION_FIELDS = ["conversion_action." + name for name in (
    "id", "resource_name", "name", "status", "type", "category", "primary_for_goal",
    "origin", "counting_type", "click_through_lookback_window_days", "view_through_lookback_window_days",
    "attribution_model_settings.attribution_model", "google_analytics_4_settings.event_name")]
CONVERSION_METRICS = ["metrics.conversions", "metrics.conversions_value", "metrics.all_conversions", "metrics.all_conversions_value"]


def validate_report(arguments):
    period(arguments["from_date"], arguments["to_date"])
    if arguments["report"] not in REPORTS or arguments["report"] == "conversion_actions" and arguments.get("campaign_id"):
        raise ValueError("Conversion action settings are account-wide; campaign filter is not supported for this report.")


def number(raw, key):
    if key not in raw:
        return None
    try:
        value = Decimal(str(raw[key]))
        return str(value) if value.is_finite() else None
    except (ValueError, InvalidOperation):
        return None


def campaign_identity(row, requested):
    campaign_id = identifier(str((row.get("campaign") or {}).get("id") or ""))
    if requested and campaign_id != requested:
        raise problem("google_ads_report_scope_mismatch", "نتيجة جوجل لا تطابق الحملة المطلوبة.", 502)
    return campaign_id


async def read_report(client, arguments):
    validate_report(arguments)
    start, end = period(arguments["from_date"], arguments["to_date"])
    report = arguments["report"]
    campaign_id = identifier(arguments["campaign_id"]) if arguments.get("campaign_id") else None
    where = f"segments.date BETWEEN '{start}' AND '{end}'"
    if campaign_id:
        where += f" AND campaign.id = {campaign_id}"
    if report == "conversion_actions":
        fields, root = ACTION_FIELDS, "conversion_action"
        where = "conversion_action.status != 'REMOVED' ORDER BY conversion_action.id"
        required = fields[:7]
    elif report == "conversion_daily":
        root = "campaign"
        fields = ["campaign.id", "campaign.name", "segments.date", "segments.conversion_action", *CONVERSION_METRICS]
        required = fields
        where += " ORDER BY segments.date, campaign.id, segments.conversion_action"
    else:
        pmax = report == "pmax_search_terms"
        root = "campaign_search_term_view" if pmax else "search_term_view"
        fields = ["campaign.id", "campaign.name", f"{root}.search_term", *METRICS]
        if pmax:
            where += " AND campaign.advertising_channel_type = 'PERFORMANCE_MAX'"
        else:
            fields += ["ad_group.id", "ad_group.name", "search_term_view.status"]
        required = ["campaign.id", f"{root}.search_term", *METRICS[:5]] + ([] if pmax else ["ad_group.id"])
        where += f" ORDER BY metrics.cost_micros DESC, campaign.id, {root}.search_term" + ("" if pmax else ", ad_group.id")
    rows, rows_complete, gaps = await compatible_read(client, fields, root, where, required=required)
    items = []
    for row in rows:
        if report == "conversion_actions":
            action = row.get("conversionAction") or {}
            # Conversion ownership can legitimately be a manager account.
            # Keep the numeric action identity, not scripts/tags/URLs or secrets.
            items.append({"id": identifier(str(action.get("id") or "")), "name": action.get("name"),
                "status": action.get("status"), "type": action.get("type"), "category": action.get("category"),
                "primary_for_goal": action.get("primaryForGoal", False), "origin": action.get("origin"),
                "counting_type": action.get("countingType"),
                "click_lookback_days": action.get("clickThroughLookbackWindowDays"),
                "view_lookback_days": action.get("viewThroughLookbackWindowDays"),
                "attribution_model": (action.get("attributionModelSettings") or {}).get("attributionModel"),
                "ga4_event_name": (action.get("googleAnalytics4Settings") or {}).get("eventName")})
            continue
        item = {"campaign_id": campaign_identity(row, campaign_id), "campaign_name": (row.get("campaign") or {}).get("name")}
        if report == "conversion_daily":
            segments, metrics = row.get("segments") or {}, row.get("metrics") or {}
            day = segments.get("date")
            try:
                valid_day = isinstance(day, str) and date.fromisoformat(day).isoformat() == day and start <= day <= end
            except ValueError:
                valid_day = False
            if not valid_day:
                raise problem("google_ads_report_scope_mismatch", "تاريخ النتيجة لا يطابق الفترة المطلوبة.", 502)
            # A resource reference contains only numeric identities, not tag data.
            reference = segments.get("conversionAction") or ""
            if not re.fullmatch(r"customers/[0-9]{1,30}/conversionActions/[0-9]{1,30}", reference):
                raise problem("google_ads_invalid_report", "مرجع إجراء التحويل غير صالح.", 502)
            item.update(date=day, conversion_action=reference, metrics={
                "conversions": number(metrics, "conversions"), "conversion_value": number(metrics, "conversionsValue"),
                "all_conversions": number(metrics, "allConversions"), "all_conversion_value": number(metrics, "allConversionsValue")})
        else:
            term = row.get("campaignSearchTermView" if report == "pmax_search_terms" else "searchTermView") or {}
            # Resource names encode the raw query in base64. Never return them:
            # doing so could bypass text PII redaction on the readable term.
            item.update(search_term=term.get("searchTerm"), metrics=native_metrics(row))
            if report == "search_terms":
                group = row.get("adGroup") or {}
                item.update(group_id=identifier(str(group.get("id") or "")), group_name=group.get("name"), targeting_status=term.get("status"))
        items.append(item)
    page, limit = arguments.get("page", 1), arguments.get("limit", 25)
    offset = (page - 1) * limit
    return {"report": report, "items": items[offset:offset + limit], "complete": rows_complete and not gaps,
        "rows_complete": rows_complete, "field_gaps": gaps,
        "range": {"from_date": start, "to_date": end},
        "date_basis": "current_settings" if report == "conversion_actions" else "ad_interaction_date",
        "zero_rows_may_be_omitted": report != "conversion_actions",
        "coverage": {"entity_type": root, "campaign_id": campaign_id,
                     "performance_max_included": report != "search_terms",
                     "search_term_privacy_filter_applies": report in {"search_terms", "pmax_search_terms"}},
        "pagination": {"page": page, "limit": limit, "total": len(items) if rows_complete else None,
                       "has_more": len(items) > offset + limit, "truncated": not rows_complete, "row_cap": MAX_ROWS,
                       "narrow_period_or_campaign_required": not rows_complete}}


class _ReadCoverage:
    """Observe MCP reads without altering native snapshot/write preconditions."""
    def __init__(self, client):
        self.client = client
        self.requested, self.selected = set(), set()

    def __getattr__(self, name):
        return getattr(self.client, name)

    async def field_metadata(self, fields):
        metadata = await self.client.field_metadata(fields)
        self.requested.update(fields)
        self.selected.update(field for field in fields if metadata.get(field, {}).get("selectable") is True)
        return metadata


async def read_configuration(client, campaign_id):
    coverage = _ReadCoverage(client)
    configuration = await snapshot(coverage, campaign_id, children=True)
    unavailable = coverage.requested - coverage.selected
    parents = {field for field in unavailable if any(selected.startswith(field + ".") for selected in coverage.selected)}
    gaps = sorted(unavailable - parents)
    return {"configuration": configuration, "rows_complete": True,
        "complete": not gaps and not configuration.get("creative_asset_gaps"), "field_gaps": gaps,
        "coverage": {"scope": "requested_read_fields_only", "all_provider_fields_verified": False,
                     "selected_field_count": len(coverage.selected), "parent_fields_with_selected_children": sorted(parents)}}
