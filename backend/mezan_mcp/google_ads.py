"""Opt-in Google Ads reads through the existing Mezan account boundary.

OAuth subjects are explicitly bound to live Mezan users. Neither tool arguments
nor OAuth tenant claims can manufacture an owner identity. Provider credentials
and GAQL stay inside the existing Google services.
"""
from __future__ import annotations

import hashlib
import asyncio
import json
import os
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from fastapi import HTTPException

from .security import Principal, sanitize_output

GOOGLE_READ_SCOPE = "mezan:google_ads:read"
GOOGLE_WRITE_SCOPE = "mezan:google_ads:write"
BINDINGS = "mezan_mcp_actor_bindings_v1"
USER_PROJECTION = {"_id": 0, "id": 1, "role": 1, "created_by": 1,
                   "disabled": 1, "is_active": 1, "deleted_at": 1,
                   "extra_permissions": 1, "denied_permissions": 1}
ID = {"type": "string", "pattern": "^[0-9]{1,30}$", "minLength": 1, "maxLength": 30}
DATE = {"type": "string", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$", "minLength": 10, "maxLength": 10}
IDENTITY_FIELDS = {"id", "account_id", "customer_id", "campaign_id", "created_campaign_id", "group_id", "conversion_action_id"}
RESOURCE_FIELDS = {"resource_name", "resourceName", "campaign", "campaignBudget", "adGroup", "asset", "conversion_action", "custom_conversion_goal"}


def safe_output(value):
    """Preserve bounded ad structures and numeric IDs without hiding PII.

    The diagnostic sanitizer intentionally clips arrays to 100 and nesting to
    seven levels. Google creatives can exceed those shapes; refuse oversize
    responses instead of silently declaring truncated configuration complete.
    """
    visited = 0
    def clean(item, key="", depth=0):
        nonlocal visited
        visited += 1
        if depth > 20 or visited > 50000:
            raise HTTPException(422, {"code": "google_ads_mcp_response_limit"})
        if isinstance(item, dict):
            allowed = sanitize_output({name: None for name in item})
            return {name: clean(child, name, depth + 1) for name, child in item.items() if name in allowed}
        if isinstance(item, (list, tuple)):
            if len(item) > 2000:
                raise HTTPException(422, {"code": "google_ads_mcp_response_limit"})
            return [clean(child, depth=depth + 1) for child in item]
        if isinstance(item, str):
            # Approval identifiers are opaque digests, not contact details.
            # Redacting digit runs inside them would invalidate user approval.
            if key in {"proposal_id", "draft_id", "confirmation_digest"} and re.fullmatch(r"[a-f0-9]{32}|[a-f0-9]{64}", item):
                return item
            if key in IDENTITY_FIELDS and re.fullmatch(r"[0-9]{1,30}", item):
                return item
            if key in RESOURCE_FIELDS and re.fullmatch(r"customers/[0-9]{1,30}/[A-Za-z]+/[A-Za-z0-9_~.]+", item):
                return item
        return sanitize_output(item)
    result = clean(value)
    if len(json.dumps(result, ensure_ascii=False).encode()) > 1024 * 1024:
        raise HTTPException(422, {"code": "google_ads_mcp_response_limit"})
    return result


def enabled():
    return os.environ.get("MEZAN_MCP_GOOGLE_ADS_READ_ENABLED", "").lower() == "true"


def write_enabled():
    return enabled() and os.environ.get("MEZAN_MCP_GOOGLE_ADS_WRITE_ENABLED", "").lower() == "true"


def binding_id(issuer, subject, tenant_id):
    identity = json.dumps([issuer, subject, tenant_id], ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(identity.encode()).hexdigest()


def descriptors(tool_factory):
    if not enabled():
        return []
    tools = [
        tool_factory("mezan_google_ads_accounts", "Google Ads accounts",
                     "List Google accounts connected to this Mezan store. Connection metadata is not proof of current provider availability."),
        tool_factory("mezan_google_ads_workspace", "Google Ads performance and creatives",
                     "Read campaigns, groups, ads or assets for an explicit account and inclusive account-local dates (at most 93 days). Check complete, field_gaps and pagination before conclusions. Totals and daily series have explicit scopes; conversion value is Google-attributed revenue, not profit.",
                     {"account_id": ID, "from_date": DATE, "to_date": DATE,
                      "entity_type": {"type": "string", "enum": ["campaigns", "groups", "ads", "assets"], "default": "campaigns"},
                      "campaign_id": ID, "group_id": ID,
                      "page": {"type": "integer", "minimum": 1, "maximum": 2000, "default": 1},
                      "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 25}},
                     ["account_id", "from_date", "to_date"], open_world=True),
        tool_factory("mezan_google_ads_campaign", "Google Ads campaign settings",
                     "Read one campaign's current settings and child entities, including targeting and creatives. This is configuration, not period performance. No ad changes are performed.",
                     {"account_id": ID, "campaign_id": ID}, ["account_id", "campaign_id"], open_world=True),
        tool_factory("mezan_google_ads_conversion_goals", "Google Ads conversion goals",
                     "Read account conversion goals and whether they are used for bidding. This does not prove tracking accuracy or order attribution.",
                     {"account_id": ID}, ["account_id"], open_world=True),
        tool_factory("mezan_google_ads_conversion_diagnostics", "Google Ads campaign conversion diagnostics",
                     "Read current campaign/account/custom goal selection, purchase-action settings and period metrics by conversion action. "
                     "Missing fields remain unknown. Dates use the verified account timezone; interaction-date and conversion-date metrics are separate. "
                     "This read cannot prove browser Purchase delivery or equate Google attribution with Salla orders. No tags, customer PII, sync or provider changes.",
                     {"account_id": ID, "campaign_id": ID, "from_date": DATE, "to_date": DATE,
                      "page": {"type": "integer", "minimum": 1, "maximum": 2000, "default": 1},
                      "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 25}},
                     ["account_id", "campaign_id", "from_date", "to_date"], open_world=True),
    ]
    for tool in tools:
        security = [{"type": "oauth2", "scopes": [os.environ.get("MEZAN_MCP_REQUIRED_SCOPE", "mezan:read"), GOOGLE_READ_SCOPE]}]
        tool["securitySchemes"] = security
        tool["_meta"]["securitySchemes"] = security
    return tools


def denied(code):
    return HTTPException(status_code=403, detail={"code": code})


def operator_owner_binding(issuer, subject, tenant_id):
    """One explicitly reviewed owner mapping in deployment configuration.

    This is not inferred from email/claims and never writes the database.
    A stored binding (including a disabled one) always takes precedence.
    """
    raw = os.environ.get("MEZAN_MCP_GOOGLE_ADS_OWNER_BINDING", "")
    if not raw:
        return None
    if len(raw) > 4096:
        raise denied("google_ads_mcp_binding_config_invalid")
    try:
        binding = json.loads(raw)
    except (TypeError, ValueError):
        raise denied("google_ads_mcp_binding_config_invalid") from None
    fields = {"schema_version", "issuer", "subject", "tenant_id", "actor_id", "enabled", "google_ads_write_enabled"}
    if (not isinstance(binding, dict) or set(binding) != fields
            or type(binding["schema_version"]) is not int or binding["schema_version"] != 1
            or type(binding["enabled"]) is not bool
            or type(binding["google_ads_write_enabled"]) is not bool
            or any(not isinstance(binding[key], str) or not 1 <= len(binding[key]) <= 512
                   or binding[key] != binding[key].strip() for key in ("issuer", "subject", "tenant_id", "actor_id"))
            or binding["actor_id"] != binding["tenant_id"]):
        raise denied("google_ads_mcp_binding_config_invalid")
    if (binding["issuer"], binding["subject"], binding["tenant_id"]) != (issuer, subject, tenant_id):
        return None
    return binding


async def resolve_actor(db, principal: Principal, *, write=False):
    from integrations_control_center.google_ads_management import principal as google_principal

    if not enabled() or GOOGLE_READ_SCOPE not in principal.scopes:
        raise denied("google_ads_mcp_scope_required")
    if write and (not write_enabled() or GOOGLE_WRITE_SCOPE not in principal.scopes):
        raise denied("google_ads_mcp_write_scope_required")
    issuer = (os.environ.get("MEZAN_MCP_OAUTH_ISSUER") or "").strip()
    if not issuer:
        raise denied("google_ads_mcp_binding_required")
    binding = await db[BINDINGS].find_one(
        {"_id": binding_id(issuer, principal.subject, principal.tenant_id)},
        {"issuer": 1, "subject": 1, "tenant_id": 1, "enabled": 1, "actor_id": 1, "google_ads_write_enabled": 1},
    )
    from_operator_config = binding is None
    if from_operator_config:
        binding = operator_owner_binding(issuer, principal.subject, principal.tenant_id)
    if (not binding or binding.get("enabled") is not True
            or (binding.get("issuer"), binding.get("subject"), binding.get("tenant_id")) != (issuer, principal.subject, principal.tenant_id)
            or not isinstance(binding.get("actor_id"), str) or not binding["actor_id"]):
        raise denied("google_ads_mcp_binding_required")
    if write and binding.get("google_ads_write_enabled") is not True:
        raise denied("google_ads_mcp_write_binding_required")
    user = await db.users.find_one({"id": binding["actor_id"]}, USER_PROJECTION)
    if from_operator_config and (not user or user.get("role") != "owner"):
        raise denied("google_ads_mcp_owner_binding_required")
    actor = await google_principal(db, user, write=write)
    if actor["user_id"] != principal.tenant_id:
        raise denied("google_ads_mcp_tenant_mismatch")
    return actor


def _conversion_value(row, field):
    def camel(part):
        return re.sub(r"_([a-z])", lambda match: match[1].upper(), part)
    for part in field.split("."):
        if not isinstance(row, dict):
            return None
        row = row.get(camel(part))
    return row


def _conversion_number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        value = Decimal(str(value))
        return str(value) if value.is_finite() else None
    except (ValueError, TypeError, InvalidOperation):
        return None


async def conversion_diagnostics(client, arguments, account_metadata):
    """Read only fixed GAQL seams; field availability and pagination stay explicit."""
    from integrations_control_center.google_ads_client import gaql_string, identifier, owned_resource
    from integrations_control_center.google_ads_workspace import compatible_read, period

    first, last = period(arguments["from_date"], arguments["to_date"])
    campaign_id = identifier(arguments["campaign_id"])
    resource = f"customers/{account_metadata['account_id']}/campaigns/{campaign_id}"
    where = f"campaign.id = {campaign_id}"
    dates = f"segments.date BETWEEN {gaql_string(first)} AND {gaql_string(last)}"
    page, limit = arguments.get("page", 1), arguments.get("limit", 25)
    if type(page) is not int or not 1 <= page <= 2000 or type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("Invalid conversion diagnostics page")
    metrics = ["metrics.conversions", "metrics.all_conversions", "metrics.conversions_value", "metrics.all_conversions_value"]
    by_date = ["metrics.conversions_by_conversion_date", "metrics.all_conversions_by_conversion_date",
               "metrics.conversions_value_by_conversion_date", "metrics.all_conversions_value_by_conversion_date"]
    segments = ["campaign.id", "segments.conversion_action", "segments.conversion_action_name", "segments.conversion_action_category"]
    specs = {
        "campaign": ("campaign", ["campaign.id", "campaign.name", "campaign.status", "campaign.bidding_strategy_type"], where, ("campaign.id",)),
        "campaign_goal_config": ("conversion_goal_campaign_config", ["conversion_goal_campaign_config.campaign",
            "conversion_goal_campaign_config.goal_config_level", "conversion_goal_campaign_config.custom_conversion_goal"],
            "conversion_goal_campaign_config.campaign = " + gaql_string(resource), ("conversion_goal_campaign_config.campaign",)),
        "account_goals": ("customer_conversion_goal", ["customer_conversion_goal.category", "customer_conversion_goal.origin", "customer_conversion_goal.biddable"], "", ("customer_conversion_goal.category",)),
        "campaign_goals": ("campaign_conversion_goal", ["campaign_conversion_goal.campaign", "campaign_conversion_goal.category",
            "campaign_conversion_goal.origin", "campaign_conversion_goal.biddable"], "campaign_conversion_goal.campaign = " + gaql_string(resource),
            ("campaign_conversion_goal.campaign", "campaign_conversion_goal.category")),
        "purchase_actions": ("conversion_action", ["conversion_action.id", "conversion_action.resource_name", "conversion_action.name",
            "conversion_action.category", "conversion_action.origin", "conversion_action.status", "conversion_action.type",
            "conversion_action.primary_for_goal", "conversion_action.counting_type", "conversion_action.click_through_lookback_window_days",
            "conversion_action.view_through_lookback_window_days", "conversion_action.attribution_model_settings.attribution_model",
            "conversion_action.attribution_model_settings.data_driven_model_status", "conversion_action.google_analytics_4_settings.event_name",
            "conversion_action.value_settings.default_value", "conversion_action.value_settings.default_currency_code",
            "metrics.conversion_last_conversion_date", "metrics.conversion_last_received_request_date_time"],
            "conversion_action.category = 'PURCHASE'", ("conversion_action.id", "conversion_action.category")),
        "campaign_metrics": ("campaign", ["campaign.id", "metrics.cost_micros", "metrics.impressions", "metrics.clicks", *metrics], where + " AND " + dates, ("campaign.id",)),
        "metrics_by_conversion_action": ("campaign", [*segments, *metrics], where + " AND " + dates, ("campaign.id", "segments.conversion_action")),
        "metrics_by_conversion_date": ("campaign", [*segments, *by_date], where + " AND " + dates, ("campaign.id", "segments.conversion_action")),
    }
    custom_fields = ["custom_conversion_goal.resource_name", "custom_conversion_goal.name", "custom_conversion_goal.status", "custom_conversion_goal.conversion_actions"]
    fields = sorted({field for _, selected, _, _ in specs.values() for field in selected} | set(custom_fields))
    available = await client.field_metadata(fields)
    metadata_at = datetime.now(timezone.utc).isoformat()
    admission = asyncio.Semaphore(2)

    class CheckedReads:
        async def field_metadata(self, names):
            return {name: available[name] for name in names if name in available}

        async def search(self, query):
            return await client.search(query)

    checked = CheckedReads()

    async def read(name, spec):
        root, selected, clause, required = spec
        section_page, section_limit = (1, 1) if name in {"campaign", "campaign_goal_config", "campaign_metrics", "custom_goal"} else (page, limit)
        result = {"items": [], "complete": False, "source_complete": False, "source": "google_ads_api:" + root,
            "field_gaps": [field for field in selected if available.get(field, {}).get("selectable") is not True],
            "page": section_page, "limit": section_limit, "next_page": None, "zero_rows_may_be_omitted": "metrics" in name}
        try:
            async with admission:
                rows, complete, gaps = await compatible_read(checked, selected, root, clause, required=required)
            result["source_complete"] = complete
            result["field_gaps"] = gaps
            projected = []
            for row in rows:
                if root == "campaign" and str(_conversion_value(row, "campaign.id") or "") != campaign_id:
                    raise HTTPException(409, {"code": "google_ads_campaign_identity_unproved"})
                if root in {"campaign_conversion_goal", "conversion_goal_campaign_config"} and _conversion_value(row, root + ".campaign") != resource:
                    raise HTTPException(409, {"code": "google_ads_campaign_identity_unproved"})
                item, values = {}, {}
                for field in selected:
                    value = _conversion_value(row, field) if field not in gaps else None
                    if value is None and field not in gaps:
                        result["field_gaps"].append("response_omitted:" + field)
                    key = field.split(".", 1)[1].replace(".", "_")
                    if field.startswith("metrics."):
                        if key in {"conversion_last_conversion_date", "conversion_last_received_request_date_time"}:
                            values[key] = value if isinstance(value, str) else None
                        else:
                            values[key] = _conversion_number(value)
                            if value is not None and values[key] is None:
                                result["field_gaps"].append("invalid_metric:" + field)
                    elif field == "campaign.id":
                        item["campaign_id"] = str(value) if value is not None else None
                    elif field == "conversion_action.id":
                        item["conversion_action_id"] = str(value) if value is not None else None
                    elif field == "segments.conversion_action":
                        item["conversion_action"] = value
                        match = re.fullmatch(r"customers/[0-9]+/conversionActions/([0-9]+)", str(value or ""))
                        item["conversion_action_id"] = match[1] if match else None
                    else:
                        item[key] = value
                if values:
                    if name == "campaign_metrics":
                        cost = _conversion_number(values.get("cost_micros"))
                        values["spend_native"] = str(Decimal(cost) / 1000000) if cost is not None else None
                    item["metrics"] = values
                projected.append(item)
            # Stable pages within the bounded provider batch. No hidden page is
            # claimed complete if Search reported another batch or row truncation.
            projected.sort(key=lambda row: str(row.get("conversion_action_id") or row.get("campaign_id") or row.get("category") or row.get("resource_name") or ""))
            offset = (section_page - 1) * section_limit
            result["items"] = projected[offset:offset + section_limit]
            result["next_page"] = section_page + 1 if offset + section_limit < len(projected) else None
            result["page_complete"] = not result["field_gaps"]
            result["complete"] = complete and not result["field_gaps"] and section_page == 1 and result["next_page"] is None
            result["pagination_scope"] = "bounded_native_search_batch;incomplete_source_requires_narrower_scope"
        except HTTPException as error:
            code = (error.detail or {}).get("code") if isinstance(error.detail, dict) else None
            result["error_code"] = code if isinstance(code, str) and re.fullmatch(r"google_ads_[a-z_]+", code) else "google_ads_diagnostics_section_unavailable"
            if isinstance(error.detail, dict):
                result["field_gaps"] = sorted(set(result["field_gaps"]) | {field for field in error.detail.get("fields", []) if field in selected})
                result["provider_codes"] = [code for code in error.detail.get("provider_codes", [])
                    if isinstance(code, str) and re.fullmatch(r"[A-Za-z_]+:[A-Z0-9_]+", code)][:20]
        result["observed_at"] = datetime.now(timezone.utc).isoformat()
        return name, result

    async with asyncio.timeout(45):
        sections = dict(await asyncio.gather(*(read(name, spec) for name, spec in specs.items())))
        configs = sections["campaign_goal_config"]["items"]
        custom = configs[0].get("custom_conversion_goal") if len(configs) == 1 else None
        if custom:
            try:
                owned_resource(custom, account_metadata["account_id"], "customConversionGoals")
                _, sections["custom_goal"] = await read("custom_goal", ("custom_conversion_goal", custom_fields,
                    "custom_conversion_goal.resource_name = " + gaql_string(custom), ("custom_conversion_goal.resource_name",)))
                for row in sections["custom_goal"]["items"]:
                    row["conversion_actions"] = [{"resource_name": value} for value in row.get("conversion_actions") or [] if isinstance(value, str)]
            except HTTPException:
                sections["custom_goal"] = {"items": [], "complete": False, "source_complete": False,
                    "field_gaps": [], "error_code": "google_ads_custom_goal_identity_unproved", "observed_at": datetime.now(timezone.utc).isoformat()}
        else:
            # Missing configuration cannot prove that no custom goal exists.
            absent = len(configs) == 1 and configs[0].get("custom_conversion_goal") == ""
            sections["custom_goal"] = {"items": [], "not_applicable": True if absent else None,
                "complete": absent, "source_complete": absent, "field_gaps": [] if absent else ["custom_goal_selection_unproved"],
                "observed_at": datetime.now(timezone.utc).isoformat()}
    gaps = sorted({field for section in sections.values() for field in section.get("field_gaps", [])})
    return {**sections, "read_only": True, "complete": all(section["complete"] for section in sections.values()),
        "campaign_id": campaign_id, "period": {"from_date": first, "to_date": last, "timezone": account_metadata["time_zone"]},
        "field_gaps": gaps, "field_metadata_observed_at": metadata_at,
        "configuration_time_basis": "current_settings_not_historical_period_settings",
        "primary_metrics_date_basis": "ad_interaction_date", "conversion_date_metrics_date_basis": "conversion_date",
        "browser_purchase_delivery_proven": False, "root_cause_proven": False,
        "salla_orders_read": False, "salla_attribution_is_google_attribution": False,
        "reporting_limitations": ["zero_conversion_rows_may_be_omitted_by_google", "conversion_reporting_can_be_delayed",
            "align_google_account_timezone_with_riyadh_before_comparing_salla_dates", "respect_action_attribution_model_and_lookback",
            "verify_browser_or_server_purchase_delivery_separately;configuration_is_not_delivery_proof"],
        "source": "google_ads_api:conversion_configuration_and_segmented_metrics"}


async def invoke(db, name, principal, arguments, *, client_factory=None):
    from integrations_control_center.google_ads_client import GoogleAdsClient
    from integrations_control_center.google_ads_management import available_accounts, account_client
    from integrations_control_center.google_ads_workspace import read_google_workspace, google_lookup

    actor = await resolve_actor(db, principal)
    if name == "mezan_google_ads_conversion_diagnostics":
        from integrations_control_center.google_ads_workspace import period
        from integrations_control_center.google_ads_client import identifier
        period(arguments["from_date"], arguments["to_date"])
        identifier(arguments["campaign_id"])
    if name == "mezan_google_ads_accounts":
        return {"accounts": await available_accounts(db, actor["user_id"]),
                "source": "mezan_google_ads_connections", "observed_at": datetime.now(timezone.utc).isoformat()}
    factory = client_factory or GoogleAdsClient
    if name == "mezan_google_ads_workspace":
        if arguments.get("group_id") and arguments.get("entity_type", "campaigns") == "campaigns":
            raise ValueError("group_id cannot filter campaign performance")
        if arguments.get("group_id") and not arguments.get("campaign_id"):
            raise ValueError("campaign_id is required with group_id")
        if arguments.get("entity_type") in {"groups", "ads"} and not arguments.get("campaign_id"):
            raise ValueError("campaign_id is required for groups and ads")
        result = await read_google_workspace(db, actor, **arguments, client_factory=factory, persist_facts=False)
        # The web response duplicates the entire campaign list alongside the
        # paginated items. Keep MCP paginated and avoid ambiguous parent totals.
        result.pop("campaigns", None)
        result["totals_scope"] = {"entity_type": "campaigns", "account_id": arguments["account_id"], "campaign_id": arguments.get("campaign_id")}
        result["daily_scope"] = {"entity_type": "account", "account_id": arguments["account_id"]}
        return result
    client, _ = await account_client(db, actor["user_id"], arguments["account_id"], client_factory=factory)
    try:
        if name == "mezan_google_ads_conversion_diagnostics":
            try:
                async with asyncio.timeout(45):
                    metadata = await client.account_metadata()
                    data = await conversion_diagnostics(client, arguments, metadata)
                return {**data, **metadata, "source": "google_ads_api", "observed_at": datetime.now(timezone.utc).isoformat()}
            except TimeoutError:
                raise HTTPException(503, {"code": "google_ads_diagnostics_timeout"}) from None
        metadata = await client.account_metadata()
        if name == "mezan_google_ads_campaign":
            data = {"configuration": await client.campaign_snapshot(arguments["campaign_id"], children=True), "complete": True}
        elif name == "mezan_google_ads_conversion_goals":
            data = await google_lookup(client, "conversion_goals")
        else:
            raise ValueError("Unknown Google Ads tool")
        return {**data, **metadata, "source": "google_ads_api", "observed_at": datetime.now(timezone.utc).isoformat()}
    finally:
        await client.close()
