"""Scoped Snapchat tools over Mezan's existing native management workflows."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import os
import re
from urllib.parse import parse_qs, urlsplit

from fastapi import HTTPException

from .google_ads import BINDINGS, binding_id
from .security import Principal, sanitize_output

READ_SCOPE = "mezan:snapchat_ads:read"
WRITE_SCOPE = "mezan:snapchat_ads:write"
READ_NAMES = frozenset("mezan_snapchat_" + s for s in (
    "capabilities", "accounts", "profiles", "pixels", "search_products", "targeting_options",
    "workspace", "campaign", "publication", "change_proposal"))
WRITE_NAMES = frozenset("mezan_snapchat_" + s for s in (
    "save_draft", "preview", "execute", "review", "reconcile", "upload_file_video", "media_status",
    "change_preview", "change_execute", "change_reconcile"))
NAMES = READ_NAMES | WRITE_NAMES
ID = {"type": "string", "minLength": 1, "maxLength": 160, "pattern": r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$"}
DIGEST = {"type": "string", "minLength": 64, "maxLength": 64, "pattern": "^[a-f0-9]{64}$"}
DATE = {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"}
PAGE = {"type": "integer", "minimum": 1, "maximum": 10000, "default": 1}
LIMIT = {"type": "integer", "minimum": 1, "maximum": 100, "default": 25}


def fail(code, status=403):
    raise HTTPException(status, {"code": "snapchat_mcp_" + code})


def enabled():
    return os.getenv("MEZAN_MCP_SNAPCHAT_READ_ENABLED", "").lower() == "true"


def write_enabled():
    return enabled() and os.getenv("MEZAN_MCP_SNAPCHAT_WRITE_ENABLED", "").lower() == "true"


def descriptors(factory):
    if not enabled():
        return []
    tools = []
    def add(suffix, title, description, properties=None, required=None, *, schema=None, destructive=False):
        tool = factory("mezan_snapchat_" + suffix, title, description, properties, required, open_world=True)
        if schema is not None:
            tool["inputSchema"] = schema
        write = tool["name"] in WRITE_NAMES
        security = [{"type": "oauth2", "scopes": [os.getenv("MEZAN_MCP_REQUIRED_SCOPE", "mezan:read"),
                    READ_SCOPE, *([WRITE_SCOPE] if write else [])]}]
        tool["securitySchemes"] = security
        tool["_meta"]["securitySchemes"] = security
        tool["annotations"].update(readOnlyHint=not write, destructiveHint=destructive, idempotentHint=True)
        tools.append(tool)
        return tool
    add("capabilities", "Snapchat capabilities and authorization",
        "Read enabled Snapchat capabilities, budget units, permission requirements and native write gates. Check before planning. No ad changes.")
    add("accounts", "Snapchat ad accounts",
        "Read this owner's connected and selected Snapchat accounts with their own currency and timezone. Never mix USD and SAR or assume Riyadh time for a USD account.")
    add("profiles", "Snapchat Public Profiles",
        "Read complete account-linked Public Profile identities and permission diagnostics. A 403 may require Snap app allowlisting, owner profile role/linking or reauthorization; never invent an identity.",
        {"account_id": ID}, ["account_id"])
    add("pixels", "Snapchat account pixels",
        "Read live pixels associated with the explicit selected account. Purchase eligibility is checked again during native publication preflight.",
        {"account_id": ID}, ["account_id"])
    add("search_products", "Search products for Snapchat ads",
        "Search the current Mezan product catalogue by literal name, SKU or Salla product ID. Exact SKU/ID matches come first; service/custom and unlimited-stock products are supported. Returns the customer URL, image and price. Follow pagination.",
        {"query": {"type": "string", "maxLength": 200, "default": ""}, "limit": LIMIT,
         "offset": {"type": "integer", "minimum": 0, "maximum": 100000, "default": 0}})
    add("targeting_options", "Discover Snapchat targeting options",
        "Read official targeting options for the selected account and country, or its existing custom/lookalike/retargeting audience segments. Use returned identifiers, never invented gift interests. Shopper segments are US-only. Follow next_cursor; complete refers to this catalogue, not estimated audience size.",
        {"account_id": ID, "country": {"type": "string", "pattern": "^[a-zA-Z]{2}$"},
         "kind": {"type": "string", "enum": ["options", "countries", "regions", "metros", "postal_codes", "age", "gender", "languages", "interests", "visitation", "shoppers", "segments"], "default": "options"},
         "cursor": {"type": "string", "maxLength": 256},
         "query": {"type": "string", "maxLength": 120, "default": ""}}, ["account_id", "country"])
    add("workspace", "Snapchat results and sales",
        "Read saved native Mezan Snapchat reports for an explicit account and inclusive account-local dates. Purchases/ROAS from Snapchat and Salla-attributed sales are different evidence. Check completeness, source timestamps and pagination. No sync or accounting writes.",
        {"account_id": ID, "from_date": DATE, "to_date": DATE,
         "entity_type": {"type": "string", "enum": ["campaigns", "groups", "ads"], "default": "campaigns"},
         "campaign_id": ID, "group_id": ID, "page": PAGE, "limit": LIMIT,
         "action_report_time": {"type": "string", "enum": ["conversion", "impression"], "default": "conversion"}},
        ["account_id", "from_date", "to_date"])
    add("campaign", "Read Snapchat campaign configuration",
        "Read back a live campaign and bounded child groups and ads in this account. Includes actual configured/delivery/review statuses and budgets; ACTIVE alone does not prove delivery.",
        {"account_id": ID, "campaign_id": ID}, ["account_id", "campaign_id"])
    add("publication", "Read Snapchat publication plan",
        "Read the exact saved native draft/publication and verified provider IDs. An uncertain or running result is not completed publication.",
        {"publication_id": DIGEST}, ["publication_id"])
    add("change_proposal", "Read Snapchat change proposal",
        "Read a saved native campaign/group/ad/creative proposal and its approval, verification and recovery state. No ad changes.",
        {"proposal_id": ID}, ["proposal_id"])
    if write_enabled():
        from integrations_control_center.snapchat_campaign_publication import PublicationInput
        from integrations_control_center.snapchat_campaign_management import SnapchatManagementProposalInput
        for suffix, title, description in (
            ("save_draft", "Save complete Snapchat draft", "Save a typed complete campaign plan in Mezan without creating Snapchat entities. Reuse its idempotency key only for identical input. Requires preview before execution."),
            ("preview", "Preview complete Snapchat ad", "Validate and save the native product/video/profile/pixel campaign plan. No live ad write. Review exact currency, timezone, total cap, targeting, schedule and fees/taxes availability. Preserve publication_id, confirm_token and revision. Native lifetime_spend_cap_micro is the media spend ceiling; taxes/fees are separate."),
        ):
            add(suffix, title, description, schema=PublicationInput.model_json_schema())
        approval = {"publication_id": DIGEST, "confirm_token": {"type": "string", "minLength": 16, "maxLength": 240},
                    "expected_revision": {"type": "integer", "minimum": 1}}
        add("execute", "Publish approved Snapchat ad",
            "Approve and schedule ONLY the exact native preview authorized by the owner. Creates the campaign/group/creative/ad and may start paid delivery. Existing user authorization persists; do not invent it. On unknown outcome read publication/reconcile; NEVER create a replacement with a new key. Completion requires verified provider readback and actual review/delivery status.",
            approval, list(approval), destructive=True)
        add("reconcile", "Reconcile Snapchat publication",
            "Read back an interrupted native publication without replaying an unknown mutation. This does not grant approval or create a replacement campaign.",
            {"publication_id": DIGEST}, ["publication_id"])
        add("review", "Review remaining Snapchat publication",
            "Refresh the exact remaining native plan and its expired approval after fresh product, media, identity and pixel checks. Keeps original campaign and step identities; no ad writes. Review the remaining plan and use its new confirm_token and revision with execute only when authorized.",
            {"publication_id": DIGEST}, ["publication_id"])
        file_schema = {"type": "object", "properties": {k: {"type": "string"} for k in ("download_url", "file_id", "mime_type", "file_name")},
                       "required": ["download_url", "file_id"], "additionalProperties": False}
        upload = add("upload_file_video", "Upload ChatGPT MP4 to Snapchat",
            "Transfer an MP4/MOV supplied in this ChatGPT conversation directly through Mezan to Snapchat (max 32 MB). Host injects the private file URL; do not pass a local path or arbitrary URL. No public storage. Reuse the SAME idempotency key on retry. Returns media_upload_id/upload_id and readiness; processing/unknown must be checked with media_status, never re-uploaded as a new media.",
            {"account_id": ID, "file": file_schema, "name": {"type": "string", "minLength": 1, "maxLength": 200},
             "ai_generated": {"type": "boolean", "default": False}, "idempotency_key": ID},
            ["account_id", "file", "name", "idempotency_key"], destructive=True)
        upload["_meta"]["openai/fileParams"] = ["file"]
        add("media_status", "Check Snapchat video processing",
            "Read and reconcile the exact native uploaded media until ready_for_creative=true. Does not create media or upload bytes. A missing receipt or PENDING_UPLOAD never proves a failed upload.",
            {"upload_id": DIGEST}, ["upload_id"])
        change_schema = SnapchatManagementProposalInput.model_json_schema()
        # Publication grants are server-owned; MCP may not forge parent plans.
        change_schema["properties"].pop("publication_id", None)
        add("change_preview", "Preview Snapchat campaign change",
            "Prepare the existing native governed campaign/group/ad/creative change: create paused entities, pause/resume, update budget/bid/targeting or creative. User scope, financial settings proof, currency, limits, drift and shared creative impact apply. No ad write; retain proposal_id, confirm_token and revision.",
            schema=change_schema)
        change_approval = {"proposal_id": ID, "confirm_token": approval["confirm_token"], "expected_revision": approval["expected_revision"]}
        add("change_execute", "Execute approved Snapchat change",
            "Apply only the exact native proposal authorized by the owner; may affect spend. Existing native approval, expiry, status, lease and readback gates remain in force. Unknown outcome must use change_reconcile; do not replay under a new key.",
            change_approval, list(change_approval), destructive=True)
        add("change_reconcile", "Reconcile Snapchat change",
            "Read provider state for an uncertain native proposal and update its verification. Never resubmits the write.",
            {"proposal_id": ID}, ["proposal_id"])
    return tools


def operator_owner_binding(issuer, subject, tenant):
    raw = os.getenv("MEZAN_MCP_SNAPCHAT_OWNER_BINDING", "")
    if not raw:
        return None
    try:
        value = json.loads(raw) if len(raw) <= 4096 else None
    except (ValueError, TypeError):
        fail("binding_config_invalid")
    keys = {"schema_version", "issuer", "subject", "tenant_id", "actor_id", "enabled", "snapchat_ads_read_enabled", "snapchat_ads_write_enabled"}
    if (not isinstance(value, dict) or set(value) != keys or type(value.get("schema_version")) is not int
            or value["schema_version"] != 1 or any(type(value.get(k)) is not bool for k in ("enabled", "snapchat_ads_read_enabled", "snapchat_ads_write_enabled"))
            or any(not isinstance(value.get(k), str) or not 1 <= len(value[k]) <= 512 or value[k] != value[k].strip()
                   for k in ("issuer", "subject", "tenant_id", "actor_id")) or value["actor_id"] != value["tenant_id"]):
        fail("binding_config_invalid")
    return value if (value["issuer"], value["subject"], value["tenant_id"]) == (issuer, subject, tenant) else None


async def resolve_actor(db, principal: Principal, *, write=False):
    if not enabled() or READ_SCOPE not in principal.scopes or os.getenv("MEZAN_MCP_REQUIRED_SCOPE", "mezan:read") not in principal.scopes:
        fail("read_scope_required")
    if write and (not write_enabled() or WRITE_SCOPE not in principal.scopes):
        fail("write_scope_required")
    issuer = os.getenv("MEZAN_MCP_OAUTH_ISSUER", "").strip()
    if not issuer:
        fail("binding_required")
    binding = await db[BINDINGS].find_one({"_id": binding_id(issuer, principal.subject, principal.tenant_id)},
        {"issuer": 1, "subject": 1, "tenant_id": 1, "actor_id": 1, "enabled": 1,
         "snapchat_ads_read_enabled": 1, "snapchat_ads_write_enabled": 1})
    if binding is None:
        binding = operator_owner_binding(issuer, principal.subject, principal.tenant_id)
    if (not binding or binding.get("enabled") is not True or binding.get("snapchat_ads_read_enabled") is not True
            or (binding.get("issuer"), binding.get("subject"), binding.get("tenant_id")) != (issuer, principal.subject, principal.tenant_id)
            or binding.get("actor_id") != principal.tenant_id):
        fail("binding_required")
    if write and binding.get("snapchat_ads_write_enabled") is not True:
        fail("write_binding_required")
    user = await db.users.find_one({"id": binding["actor_id"]}, {"_id": 0, "id": 1, "role": 1,
        "disabled": 1, "is_active": 1, "deleted_at": 1})
    if (not user or user.get("role") != "owner" or user.get("disabled") is True
            or user.get("is_active") is False or user.get("deleted_at")):
        fail("active_owner_required")
    return user


def safe_output(value):
    """Bound the public projection while preserving executable approval IDs."""
    private = {"_id", "user_id", "tenant_id", "actor_id", "approved_by", "executed_by", "download_url",
               "raw_salla", "raw_salla_details", "order_rows", "customer_name", "customer"}
    visited = 0
    def clean(item, key="", depth=0):
        nonlocal visited
        visited += 1
        if depth > 22 or visited > 50000:
            fail("response_limit", 422)
        if isinstance(item, dict):
            allowed = sanitize_output({str(k): None for k in item})
            return {str(k): clean(v, str(k), depth + 1) for k, v in item.items()
                    if str(k) in allowed and str(k) not in private
                    and not (str(k) == "orders" and isinstance(v, (dict, list)))
                    and ("token" not in str(k).lower() or str(k) == "confirm_token")}
        if isinstance(item, (list, tuple)):
            if len(item) > 2000:
                fail("response_limit", 422)
            return [clean(v, key, depth + 1) for v in item]
        if isinstance(item, datetime):
            return item.isoformat()
        if isinstance(item, str):
            if key == "confirm_token" and re.fullmatch(r"[A-Za-z0-9_-]{16,240}", item):
                return item
            if (key.endswith("_id") or key in {"id", "sha256", "plan_fingerprint", "intent_fingerprint", "idempotency_key", "sku"}) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,256}", item):
                return item
            return sanitize_output(item)
        if isinstance(item, float) and not math.isfinite(item):
            return None
        return item if isinstance(item, (int, float, bool)) or item is None else sanitize_output(item)
    result = clean(value)
    if len(json.dumps(result, ensure_ascii=False, default=str).encode()) > 1024 * 1024:
        fail("response_limit", 422)
    return result


async def _read_accounts(db, owner):
    from integrations_control_center.snapchat_account_selection import get_snapchat_account_selection
    return await get_snapchat_account_selection(db, owner)


async def _read_profiles(db, owner, account_id):
    from integrations_control_center import snapchat_media_upload as media
    return await media.get_public_profile_catalog(db, owner, account_id)


async def _targeting(provider, arguments):
    country = arguments["country"].lower()
    kind = arguments.get("kind", "options")
    if kind == "shoppers" and country != "us":
        return {"items": [], "complete": True, "available": False, "country": country,
                "reason": "snapchat_shopper_segments_us_only"}
    paths = {"options": "/targeting/v1/options", "countries": "/targeting/geo/country",
        "regions": f"/targeting/geo/{country}/region", "metros": f"/targeting/geo/{country}/metro",
        "postal_codes": f"/targeting/geo/{country}/postal_code", "age": "/targeting/demographics/age_group",
        "gender": "/targeting/demographics/gender", "languages": "/targeting/demographics/languages",
        "interests": "/targeting/v1/interests/scls", "visitation": "/targeting/v1/interests/vac",
        "shoppers": "/targeting/v1/interests/shp", "segments": f"/adaccounts/{arguments['account_id']}/segments"}
    path = paths[kind]
    params = {"country_code": country} if kind in {"options", "interests", "visitation", "shoppers"} else {}
    if kind in {"postal_codes", "interests", "visitation", "shoppers", "segments"}:
        params["limit"] = 100
    cursor = arguments.get("cursor")
    if cursor:
        if not re.fullmatch(r"[A-Za-z0-9_=-]{1,256}", cursor):
            fail("targeting_cursor_invalid", 422)
        params["cursor"] = cursor
    payload = await provider._request("GET", path, params=params)
    if str(payload.get("request_status") or payload.get("status") or "").upper() not in {"SUCCESS", "OK"}:
        fail("targeting_catalog_unavailable", 502)
    if kind == "options":
        options = payload.get("targeting_option")
        if not isinstance(options, dict) or any(not isinstance(v, list)
                or len(v) > 500 or any(not isinstance(d, str) for d in v) for v in options.values()):
            fail("targeting_catalog_incomplete", 502)
        return {"account_id": arguments["account_id"], "country": country, "kind": kind,
                "targeting_options": options, "complete": True, "source": "snapchat_ads_api"}
    rows = payload.get("segments" if kind == "segments" else "targeting_dimensions", [])
    if not isinstance(rows, list) or len(rows) > 2000 or any(not isinstance(r, dict)
            or str(r.get("sub_request_status", "SUCCESS")).upper() not in {"SUCCESS", "OK"} for r in rows):
        fail("targeting_catalog_incomplete", 502)
    next_link = (payload.get("paging") or {}).get("next_link")
    next_cursor = None
    if next_link:
        url = urlsplit(next_link)
        if url.scheme != "https" or url.hostname != "adsapi.snapchat.com" or url.port not in {None, 443} or url.username or url.password or url.path.rstrip("/") != "/v1" + path:
            fail("targeting_catalog_incomplete", 502)
        next_values = parse_qs(url.query).get("cursor") or []
        if len(next_values) != 1 or not re.fullmatch(r"[A-Za-z0-9_=-]{1,256}", next_values[0]) or next_values[0] == cursor:
            fail("targeting_catalog_incomplete", 502)
        next_cursor = next_values[0]
    query = arguments.get("query", "").strip().casefold()
    if query:
        rows = [r for r in rows if query in json.dumps(r, ensure_ascii=False).casefold()]
    return {"account_id": arguments["account_id"], "country": country, "kind": kind,
            "items": rows, "next_cursor": next_cursor, "complete": not bool(next_cursor),
            "query_scope": "current_provider_page", "source": "snapchat_ads_api", "available": True}


async def invoke(db, name, principal, arguments):
    from integrations_control_center import snapchat_campaign_management as management
    from integrations_control_center import snapchat_campaign_publication as publication
    from integrations_control_center import snapchat_media_upload as media

    actor = await resolve_actor(db, principal, write=name in WRITE_NAMES)
    owner = str(actor["id"])
    a = dict(arguments)
    suffix = name.removeprefix("mezan_snapchat_")
    if suffix == "capabilities":
        return {"provider": "snapchat_ads", "read_enabled": enabled(), "write_enabled": write_enabled(),
            "native_mutations_enabled": management.snapchat_campaign_mutations_enabled(),
            "native_activation_enabled": management.snapchat_campaign_activation_enabled(),
            "budget_units_per_currency": 1000000, "currencies": ["USD", "SAR"],
            "lifetime_cap": "native_campaign_lifetime_spend_cap_micro", "fees_and_taxes_included": False,
            "video_max_bytes": media.MAX_VIDEO_BYTES, "video_file_types": list(media.VIDEO_TYPES),
            "reauthorization_path": "/integrations-v2?provider=snapchat_ads",
            "approval_flow": ["preview", "owner_authorization", "execute", "provider_readback"],
            "automatic_improvement": "only_with_existing_owner_policy_and_native_limits"}
    if suffix == "accounts":
        return await _read_accounts(db, owner)
    if suffix == "profiles":
        return await _read_profiles(db, owner, a["account_id"])
    if suffix == "search_products":
        from campaign_product_catalog import get_snapchat_ad_products
        return await get_snapchat_ad_products(db, owner, **a)
    if suffix in {"pixels", "targeting_options", "campaign"}:
        await management._selected_account(db, owner, a["account_id"])
        provider = management.SnapchatManagementProvider(db, owner)
        if suffix == "pixels":
            return {"account_id": a["account_id"], "pixels": await provider.list_account_pixels(a["account_id"]),
                    "complete": True, "observed_at": datetime.now(timezone.utc).isoformat()}
        if suffix == "targeting_options":
            return await _targeting(provider, a)
        campaign = await provider.read_entity("campaign", a["campaign_id"])
        if str(campaign.get("ad_account_id") or "") != a["account_id"]:
            fail("campaign_account_mismatch", 404)
        groups = await provider._list_complete(f"/campaigns/{a['campaign_id']}/adsquads", plural="adsquads", singular="adsquad")
        ads = await provider._list_complete(f"/campaigns/{a['campaign_id']}/ads", plural="ads", singular="ad")
        return {"campaign": campaign, "groups": groups, "ads": ads, "complete": True, "source": "snapchat_ads_api"}
    if suffix == "workspace":
        from .snapchat_reporting import read_workspace
        return await read_workspace(db, owner, a)
    if suffix == "upload_file_video":
        from .snapchat_file_upload import upload
        return await upload(db, owner, a)
    if suffix == "media_status":
        result = await media.reconcile_media_upload(db, owner, a["upload_id"])
        return {**result, "media_upload_id": result["upload_id"]}
    if suffix in {"save_draft", "preview"}:
        body = publication.PublicationInput.model_validate(a)
        return await (publication.save_publication_draft if suffix == "save_draft" else publication.preview_publication)(db, owner, body)
    if suffix == "publication":
        return publication._public(await publication._load(db, owner, a["publication_id"]))
    if suffix == "execute":
        row = await publication._load(db, owner, a["publication_id"])
        if row["status"] == "previewed":
            await publication.approve_publication(db, owner, a["publication_id"],
                publication.PublicationApproval.model_validate({k: a[k] for k in ("confirm_token", "expected_revision")}))
            row = await publication._load(db, owner, a["publication_id"])
        if row["status"] in {"approved", "interrupted"}:
            publication._assert_grant(row, leased=False)
            publication.schedule_publication(db, owner, a["publication_id"])
        return publication._public(row)
    if suffix == "reconcile":
        return await publication.reconcile_publication(db, owner, a["publication_id"])
    if suffix == "review":
        return await publication.review_publication(db, owner, a["publication_id"])
    if suffix == "change_preview":
        if a.get("publication_id"):
            fail("publication_grant_not_allowed", 422)
        body = management.SnapchatManagementProposalInput.model_validate({**a, "safety_protocol_version": 2})
        return await management.create_snapchat_management_proposal(db, owner, owner, body)
    if suffix in {"change_proposal", "change_execute", "change_reconcile"}:
        proposal_id = management._identifier(a["proposal_id"], field="proposal_id")
        row = await db[management.PROPOSAL_COLLECTION].find_one({"user_id": owner, "proposal_id": proposal_id}, {"_id": 0})
        if not row:
            fail("proposal_not_found", 404)
        if suffix == "change_proposal":
            return management._public_proposal(row)
        if suffix == "change_reconcile":
            return await management.reconcile_snapchat_management_proposal(db, owner, owner, proposal_id)
        if row["status"] in {"previewed", "previewed_v2"}:
            await management.approve_snapchat_management_proposal(db, owner, owner, proposal_id,
                management.SnapchatManagementApprovalInput.model_validate({k: a[k] for k in ("confirm_token", "expected_revision")}))
        return await management.execute_snapchat_management_proposal(db, owner, owner, proposal_id)
    raise ValueError("Unknown Snapchat MCP tool")
