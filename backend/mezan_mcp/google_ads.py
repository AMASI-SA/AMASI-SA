"""Opt-in Google Ads reads through the existing Mezan account boundary.

OAuth subjects are explicitly bound to live Mezan users. Neither tool arguments
nor OAuth tenant claims can manufacture an owner identity. Provider credentials
and GAQL stay inside the existing Google services.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone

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
IDENTITY_FIELDS = {"id", "account_id", "customer_id", "campaign_id", "created_campaign_id", "group_id"}
RESOURCE_FIELDS = {"resource_name", "resourceName", "campaign", "campaignBudget", "adGroup", "asset", "conversion_action"}
METRIC_FIELDS = {"spend_native", "spend", "impressions", "clicks", "conversions", "conversion_value_native",
                 "conversion_value", "ctr", "cpc_native", "roas", "all_conversions", "all_conversion_value"}


def safe_output(value):
    """Preserve bounded ad structures and numeric IDs without hiding PII.

    The diagnostic sanitizer intentionally clips arrays to 100 and nesting to
    seven levels. Google creatives can exceed those shapes; refuse oversize
    responses instead of silently declaring truncated configuration complete.
    """
    visited = 0
    def clean(item, key="", depth=0, parent=""):
        nonlocal visited
        visited += 1
        if depth > 20 or visited > 50000:
            raise HTTPException(422, {"code": "google_ads_mcp_response_limit"})
        if isinstance(item, dict):
            allowed = sanitize_output({name: None for name in item})
            return {name: clean(child, name, depth + 1, key) for name, child in item.items() if name in allowed}
        if isinstance(item, (list, tuple)):
            if len(item) > 2000:
                raise HTTPException(422, {"code": "google_ads_mcp_response_limit"})
            return [clean(child, key=key if isinstance(child, dict) else "", depth=depth + 1, parent=parent) for child in item]
        if isinstance(item, str):
            # Only typed performance values, never names, terms or ad text.
            # Canonical decimal syntax excludes phone-style leading zeroes.
            if parent in {"metrics", "totals", "daily"} and key in METRIC_FIELDS and re.fullmatch(r"-?(?:0|[1-9][0-9]{0,29})(?:\.[0-9]{1,40})?(?:E[+-]?[0-9]{1,3})?", item):
                return item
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
        tool_factory("mezan_google_ads_diagnostics", "Google Ads conversion and search diagnostics",
                     "Read bounded conversion action settings, daily conversions by action, Search terms or Performance Max terms. Explicit account-local dates, up to 93 days. Check complete, field_gaps and pagination. Zero conversion rows and private search terms may be omitted by Google; absence does not prove no sales. No tracking or campaign changes.",
                     {"account_id": ID, "from_date": DATE, "to_date": DATE, "campaign_id": ID,
                      "report": {"type": "string", "enum": ["conversion_actions", "conversion_daily", "search_terms", "pmax_search_terms"]},
                      "page": {"type": "integer", "minimum": 1, "maximum": 2000, "default": 1},
                      "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 25}},
                     ["account_id", "from_date", "to_date", "report"], open_world=True),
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


async def invoke(db, name, principal, arguments, *, client_factory=None):
    from integrations_control_center.google_ads_client import GoogleAdsClient
    from integrations_control_center.google_ads_management import available_accounts, account_client
    from integrations_control_center.google_ads_workspace import read_google_workspace, google_lookup

    actor = await resolve_actor(db, principal)
    if name == "mezan_google_ads_accounts":
        return {"accounts": await available_accounts(db, actor["user_id"]),
                "source": "mezan_google_ads_connections", "observed_at": datetime.now(timezone.utc).isoformat()}
    factory = client_factory or GoogleAdsClient
    if name == "mezan_google_ads_diagnostics":
        from .google_ads_reports import validate_report
        validate_report(arguments)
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
        metadata = await client.account_metadata()
        if name == "mezan_google_ads_campaign":
            from .google_ads_reports import read_configuration
            data = await read_configuration(client, arguments["campaign_id"])
        elif name == "mezan_google_ads_conversion_goals":
            data = await google_lookup(client, "conversion_goals")
        elif name == "mezan_google_ads_diagnostics":
            from .google_ads_reports import read_report
            data = await read_report(client, arguments)
        else:
            raise ValueError("Unknown Google Ads tool")
        return {**data, **metadata, "source": "google_ads_api", "observed_at": datetime.now(timezone.utc).isoformat()}
    finally:
        await client.close()
