"""Opt-in product tools over the same Mezan catalogue and native workflows."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import os
import re
from urllib.parse import urlparse

from fastapi import HTTPException

from .google_ads import BINDINGS, binding_id
from .security import Principal, sanitize_output, validate_public_https_url

READ_SCOPE = "mezan:products:read"
WRITE_SCOPE = "mezan:products:write"
PRODUCTS = "mezan_products_v2"
NAMES = frozenset({
    "mezan_products_capabilities", "mezan_search_products", "mezan_get_product",
    "mezan_product_categories", "mezan_product_variants", "mezan_product_offers",
    "mezan_product_preview", "mezan_product_option_values_preview", "mezan_product_option_manage_preview", "mezan_product_execute", "mezan_product_proposal",
    "mezan_product_reconcile", "mezan_product_upload_file_image", "mezan_product_file_image_receipt",
})
WRITE_NAMES = frozenset({"mezan_product_preview", "mezan_product_option_values_preview", "mezan_product_option_manage_preview", "mezan_product_execute", "mezan_product_reconcile", "mezan_product_upload_file_image", "mezan_product_file_image_receipt"})
IDENTIFIER = {"type": "string", "minLength": 1, "maxLength": 128, "pattern": "^[A-Za-z0-9][A-Za-z0-9_.:-]*$"}
PROPOSAL_ID = {"type": "string", "minLength": 32, "maxLength": 32, "pattern": "^[a-f0-9]{32}$"}
PAGE = {"type": "integer", "minimum": 1, "maximum": 10000, "default": 1}
LIMIT = {"type": "integer", "minimum": 1, "maximum": 50, "default": 25}


def fail(code, status=409):
    raise HTTPException(status, {"code": "products_mcp_" + code})


def enabled():
    return os.environ.get("MEZAN_MCP_PRODUCTS_READ_ENABLED", "").lower() == "true"


def write_enabled():
    return enabled() and os.environ.get("MEZAN_MCP_PRODUCTS_WRITE_ENABLED", "").lower() == "true"


def descriptors(factory):
    if not enabled():
        return []
    tools = [
        factory("mezan_products_capabilities", "Mezan product capabilities",
                "Read supported product fields, operations, units and connection capabilities. No product change. Check before building a complete product; product data and physical inventory have separate workflows."),
        factory("mezan_search_products", "Search Mezan products",
                "Search this store's saved Mezan catalogue by literal name, SKU, barcode or product ID. Includes hidden products when requested. Follow pagination; saved evidence is not a live Salla stock promise.",
                {"query": {"type": "string", "maxLength": 200, "default": ""},
                 "status": {"type": "string", "enum": ["all", "sale", "hidden", "out"], "default": "all"},
                 "category_id": {"type": "string", "pattern": "^[0-9]{1,30}$"},
                 "offset": {"type": "integer", "minimum": 0, "maximum": 100000, "default": 0}, "limit": LIMIT}),
        factory("mezan_get_product", "Read full product",
                "Read title, description, prices, weight, images, options and gift fields for a product belonging to this Mezan store. For the official customer product link to copy into an ad, request source=salla and use storefront.product_url; storefront.ready_to_share is true only for a live sale product with images and a valid customer link, not an ad-platform approval. Embedded variants may be partial; use mezan_product_variants for paginated live variants.",
                {"product_id": IDENTIFIER, "source": {"type": "string", "enum": ["mezan", "salla"], "default": "mezan"}},
                ["product_id"], open_world=True),
        factory("mezan_product_categories", "Read product categories",
                "Read a bounded page of Salla product categories including children and visibility. Use returned IDs for product creation or edits; follow next_page and completeness.",
                {"page": PAGE, "limit": LIMIT}, open_world=True),
        factory("mezan_product_variants", "Read product variants",
                "Read a bounded page of current variants for a product verified to belong to this Mezan store. Retains SKU, barcode, price, weight and option-value IDs. Quantities are observations, not available-to-promise guarantees.",
                {"product_id": IDENTIFIER, "page": PAGE, "limit": LIMIT}, ["product_id"], open_world=True),
        factory("mezan_product_offers", "Read product offers",
                "Read existing Salla offers or one offer by ID; requires the store's special-offer read permission. Offer configuration does not prove eligibility for a particular customer cart.",
                {"offer_id": {"type": "string", "pattern": "^[0-9]{1,30}$"}, "page": PAGE, "limit": LIMIT}, open_world=True),
        factory("mezan_product_proposal", "Read product proposal",
                "Read an immutable proposed product change and its execution/verification result. This does not publish or approve it.",
                {"proposal_id": PROPOSAL_ID}, ["proposal_id"]),
    ]
    if write_enabled():
        from .products_contract import preview_schema
        preview = factory("mezan_product_preview", "Prepare product change",
                          "Prepare an exact Mezan product create, edit, image change, option/variant change or supported special offer. Saves a native draft/proposal; no Salla mutation. Provide complete requested fields. Reuse an idempotency key only for identical input. Preserve the returned confirmation_digest and proposal_id.", open_world=True)
        preview["inputSchema"] = preview_schema()
        # The general provider operation is deliberately strict and nested.
        # A separate, simple interface prevents accidental top-level product_id
        # or untyped values while retaining the exact same native preflight.
        option_values_preview = factory(
            "mezan_product_option_values_preview", "Prepare product option values",
            "Prepare the COMPLETE ordered replacement list of names for an existing product option (e.g. children's sizes). First read mezan_get_product with source=salla and copy its exact product and option IDs. Pass product_id, option_id, value_names (strings), idempotency_key; optional option_name changes the label. No nested operation/action fields. This saves a proposal only; it does not change the Salla product. New values start without extra fees/default flags; old option value identities may be replaced. Review the effects before mezan_product_execute.",
            {"product_id": {"type": "string", "pattern": "^[1-9][0-9]{0,29}$"},
             "option_id": {"type": "string", "pattern": "^[1-9][0-9]{0,29}$"},
             "value_names": {"type": "array", "minItems": 1, "maxItems": 100,
                             "items": {"type": "string", "minLength": 1, "maxLength": 100}},
             "option_name": {"type": "string", "minLength": 1, "maxLength": 100},
             "idempotency_key": {"type": "string", "minLength": 8, "maxLength": 128,
                                 "pattern": "^[A-Za-z0-9_-]+$"}},
            ["product_id", "option_id", "value_names", "idempotency_key"], open_world=True)
        option_manage_preview = factory(
            "mezan_product_option_manage_preview", "Prepare add/edit/delete product option",
            "For an EXISTING Salla/Mezan product, safely PREVIEW a CHOICE option create, update or delete. Read mezan_get_product(source=salla) first to obtain exact product_id and (for update/delete) option_id. Set mode=create with option_name and full ordered value_names; mode=update with option_id and at least one of option_name, required, value_names; mode=delete with option_id only. Optional value_prices match each value name; service/custom products may add prices, but physical products reject direct option prices and require separate variant pricing. value_names REPLACES every old value (and may regenerate variant IDs). Delete removes the option and associated variants. No Salla change during preview; inspect planned effects and apply only with mezan_product_execute. Does NOT support free-text input creation or arbitrary Salla fields.",
            {"mode": {"type": "string", "enum": ["create", "update", "delete"]},
             "product_id": {"type": "string", "pattern": "^[1-9][0-9]{0,29}$"},
             "option_id": {"type": "string", "pattern": "^[1-9][0-9]{0,29}$"},
             "option_name": {"type": "string", "minLength": 1, "maxLength": 100},
             "required": {"type": "boolean"},
             "value_names": {"type": "array", "minItems": 1, "maxItems": 100,
                             "items": {"type": "string", "minLength": 1, "maxLength": 100}},
             "value_prices": {"type": "array", "minItems": 1, "maxItems": 100,
                              "items": {"type": "number", "minimum": 0, "maximum": 100000000}},
             "idempotency_key": {"type": "string", "minLength": 8, "maxLength": 128,
                                 "pattern": "^[A-Za-z0-9_-]+$"}},
            ["mode", "product_id", "idempotency_key"], open_world=True)
        # Host file parameters supply a temporary signed download URL; images
        # flow directly from ChatGPT to Mezan and onward to Salla, without public
        # third-party hosting. Each invocation attaches exactly one image.
        image_file = {
            "type": "object",
            "properties": {
                "download_url": {"type": "string"},
                "file_id": {"type": "string"},
                "mime_type": {"type": "string"},
                "file_name": {"type": "string"},
            },
            "required": ["download_url", "file_id"],
            "additionalProperties": False,
        }
        upload_file = factory("mezan_product_upload_file_image", "Upload ChatGPT image to product",
            "Attach one image supplied in this ChatGPT conversation directly to an existing Salla product through Mezan. Use this for uploaded image files, not a local path or text-only HTTPS link. Product ownership and OAuth grants are checked; the original file is downloaded privately and then transferred to Salla, with idempotency and provider readback. By default send only the photo: omit is_main, sort and alt unless the user explicitly asks for them. If specifying sort, use 1 through 10, never zero. Bounded automatic retry is only for pre-send connection failures. If safe_to_retry=true, resume the identical file and metadata with the SAME key; otherwise check the receipt and never replay an unknown or executing POST. Failure codes and provider HTTP status are sanitized.",
            {"product_id": {"type": "string", "pattern": "^[1-9][0-9]{0,29}$"},
             "file": image_file,
             "alt": {"type": "string", "maxLength": 250},
             "sort": {"type": "integer", "minimum": 1, "maximum": 10},
             "is_main": {"type": "boolean"},
             "idempotency_key": {"type": "string", "minLength": 8, "maxLength": 128, "pattern": "^[A-Za-z0-9_-]+$"}},
            ["product_id", "file", "idempotency_key"], open_world=True)
        upload_file["_meta"]["openai/fileParams"] = ["file"]
        tools.extend([
            preview,
            option_values_preview,
            option_manage_preview,
            upload_file,
            factory("mezan_product_file_image_receipt", "Check product image upload",
                    "Read back the exact Salla image ID attached by a prior file upload using its idempotency key. Unknown responses can be reconciled only with an exact original-file hash and a unique new Salla image ID. Never uploads the file again or treats image absence as proof of failure.",
                    {"product_id": {"type": "string", "pattern": "^[1-9][0-9]{0,29}$"},
                     "idempotency_key": {"type": "string", "minLength": 8, "maxLength": 128, "pattern": "^[A-Za-z0-9_-]+$"}},
                    ["product_id", "idempotency_key"], open_world=True),
            factory("mezan_product_execute", "Execute requested product change",
                    "Publish the exact product proposal requested or approved by the user, using its returned confirmation_digest. May create a visible product, change prices/options/media or activate offers. Respect existing user authorization; do not invent it. An unknown result must be reconciled, never resubmitted under a new key. Report verified=false/unknown honestly.",
                    {"proposal_id": PROPOSAL_ID, "confirmation_digest": {"type": "string", "pattern": "^[a-f0-9]{64}$", "minLength": 64, "maxLength": 64}},
                    ["proposal_id", "confirmation_digest"], open_world=True),
            factory("mezan_product_reconcile", "Verify uncertain product result",
                    "Read Salla and update only the recorded proposal verification after an uncertain product change. Never reissues the mutation. A pending or unverified result is not completed publication.",
                    {"proposal_id": PROPOSAL_ID}, ["proposal_id"], open_world=True),
        ])
    for tool in tools:
        write = tool["name"] in WRITE_NAMES
        scopes = [os.environ.get("MEZAN_MCP_REQUIRED_SCOPE", "mezan:read"), READ_SCOPE]
        if write:
            scopes.append(WRITE_SCOPE)
        security = [{"type": "oauth2", "scopes": scopes}]
        tool["securitySchemes"] = security
        tool["_meta"]["securitySchemes"] = security
        tool["annotations"].update(readOnlyHint=not write, destructiveHint=tool["name"] in {"mezan_product_execute", "mezan_product_upload_file_image"}, idempotentHint=True)
    return tools


def operator_owner_binding(issuer, subject, tenant_id):
    raw = os.environ.get("MEZAN_MCP_PRODUCTS_OWNER_BINDING", "")
    if not raw:
        return None
    if len(raw) > 4096:
        fail("binding_config_invalid", 403)
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        fail("binding_config_invalid", 403)
    keys = {"schema_version", "issuer", "subject", "tenant_id", "actor_id", "enabled", "products_read_enabled", "products_write_enabled"}
    if (not isinstance(value, dict) or set(value) != keys
            or type(value.get("schema_version")) is not int or value["schema_version"] != 1
            or any(type(value.get(key)) is not bool for key in ("enabled", "products_read_enabled", "products_write_enabled"))
            or any(not isinstance(value.get(key), str) or not 1 <= len(value[key]) <= 512 or value[key] != value[key].strip()
                   for key in ("issuer", "subject", "tenant_id", "actor_id"))
            or value["actor_id"] != value["tenant_id"]):
        fail("binding_config_invalid", 403)
    return value if (value["issuer"], value["subject"], value["tenant_id"]) == (issuer, subject, tenant_id) else None


async def resolve_actor(db, principal: Principal, *, write=False):
    if not enabled() or READ_SCOPE not in principal.scopes:
        fail("read_scope_required", 403)
    if write and (not write_enabled() or WRITE_SCOPE not in principal.scopes):
        fail("write_scope_required", 403)
    issuer = os.environ.get("MEZAN_MCP_OAUTH_ISSUER", "").strip()
    if not issuer:
        fail("binding_required", 403)
    binding = await db[BINDINGS].find_one({"_id": binding_id(issuer, principal.subject, principal.tenant_id)},
        {"issuer": 1, "subject": 1, "tenant_id": 1, "actor_id": 1, "enabled": 1, "products_read_enabled": 1, "products_write_enabled": 1})
    if binding is None:
        binding = operator_owner_binding(issuer, principal.subject, principal.tenant_id)
    if (not binding or binding.get("enabled") is not True or binding.get("products_read_enabled") is not True
            or (binding.get("issuer"), binding.get("subject"), binding.get("tenant_id")) != (issuer, principal.subject, principal.tenant_id)
            or binding.get("actor_id") != principal.tenant_id):
        fail("binding_required", 403)
    if write and binding.get("products_write_enabled") is not True:
        fail("write_binding_required", 403)
    user = await db.users.find_one({"id": binding["actor_id"]}, {"_id": 0, "id": 1, "role": 1, "disabled": 1, "is_active": 1, "deleted_at": 1, "created_by": 1})
    if (not user or str(user.get("role", "")).lower() != "owner"
            or user.get("disabled") is True or user.get("is_active") is False or user.get("deleted_at")):
        fail("active_owner_required", 403)
    return user


PRIVATE_KEYS = {"_id", "user_id", "tenant_id", "actor_id", "created_by", "approved_by", "created_by_name", "approved_by_name", "store_id", "raw_salla", "raw_salla_details"}
IDENTITY_KEYS = {"id", "product_id", "mezan_product_id", "salla_product_id", "option_id", "value_id", "variant_id", "offer_id", "category_id", "parent_id", "brand_id", "sku", "barcode", "gtin", "mpn", "proposal_id", "draft_id", "confirmation_digest", "source_revision", "idempotency_key", "related_option_values", "related_options", "products", "categories", "visibility_condition_option", "visibility_condition_value"}


def safe_output(value):
    """Do not clip deep options, media or variants, or corrupt numeric IDs."""
    nodes = 0
    def clean(item, key="", depth=0):
        nonlocal nodes
        nodes += 1
        if depth > 24 or nodes > 50000:
            fail("response_limit", 422)
        if isinstance(item, dict):
            allowed = sanitize_output({str(name): None for name in item})
            return {str(name): clean(child, str(name), depth + 1) for name, child in item.items()
                    if str(name) in allowed and str(name) not in PRIVATE_KEYS and "token" not in str(name).lower()}
        if isinstance(item, (list, tuple)):
            if len(item) > 2000:
                fail("response_limit", 422)
            return [clean(child, key, depth + 1) for child in item]
        if isinstance(item, datetime):
            return item.isoformat()
        if isinstance(item, str):
            if key in IDENTITY_KEYS and re.fullmatch(r"[A-Za-z0-9_.:/-]{1,256}", item):
                return item
            if key in {"url", "link", "original", "thumbnail", "main_image", "image_url", "product_url"}:
                parsed = urlparse(item)
                if parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password:
                    return item
            return sanitize_output(item)
        if isinstance(item, float) and not math.isfinite(item):
            return None
        return item if isinstance(item, (int, float, bool)) or item is None else sanitize_output(item)
    result = clean(value)
    if len(json.dumps(result, ensure_ascii=False, default=str).encode()) > 1024 * 1024:
        fail("response_limit", 422)
    return result


async def require_provider_scope(db, owner_id, scopes):
    integration = await db.salla_integrations.find_one({"user_id": owner_id}, {"_id": 0, "status": 1, "scope": 1})
    if not integration or integration.get("status") != "connected":
        fail("salla_connection_required", 409)
    granted = integration.get("scope") or []
    granted = set(re.split(r"[\s,]+", granted)) if isinstance(granted, str) else set(granted)
    if not granted.intersection(scopes):
        fail("salla_scope_required", 403)


async def get_local_product(db, owner_id, product_id):
    row = await db[PRODUCTS].find_one({"user_id": owner_id, "$or": [
        {"salla_product_id": product_id}, {"mezan_product_id": product_id}, {"id": product_id},
    ]}, {"_id": 0})
    if not row:
        fail("product_not_found", 404)
    return row


PRODUCT_FIELDS = frozenset({
    "id", "mezan_product_id", "salla_product_id", "name", "sku", "barcode", "gtin", "mpn", "description", "description_html", "short_description", "subtitle",
    "status", "product_type", "type", "weight", "weight_type", "require_shipping", "price", "regular_price", "sale_price", "sale_starts_at", "sale_ends_at", "sale_start", "sale_end", "currency",
    "quantity", "stock_quantity", "unlimited_quantity", "categories", "category", "brand", "brand_id", "main_image", "thumbnail", "images", "options", "variants", "skus", "custom_fields", "seo", "metadata", "metadata_title", "metadata_description", "promotion", "urls", "url", "slug", "source_revision", "last_synced_at", "details_synced_at", "details_loaded", "source_updated_at", "archived", "options_count", "variants_count",
})


def public_product(row):
    result = {key: value for key, value in row.items() if key in PRODUCT_FIELDS}
    raw = row.get("raw_salla_details") or row.get("raw_salla") or {}
    for key in PRODUCT_FIELDS:
        if key not in result and key in raw:
            result[key] = raw[key]
    # Details normalization historically discarded option conditions. Reuse
    # that richer snapshot only when no later content publication superseded
    # it. Native media publication owns row.images and must never be replaced
    # with the old image array retained in raw_salla_details.
    if details_current(row) and isinstance(raw, dict) and "options" in raw:
        result["options"] = raw["options"]
    promotion = result.get("promotion")
    if "short_description" not in result and isinstance(promotion, dict):
        result["short_description"] = promotion.get("sub_title")
    return result


def product_storefront(product: dict, *, live: bool) -> dict:
    """Expose the provider's customer URL, never invent a link or claim ad approval."""
    urls = product.get("urls")
    urls = urls if isinstance(urls, dict) else {}
    candidate = urls.get("customer") or product.get("url")
    link = None
    if (isinstance(candidate, str) and 0 < len(candidate) <= 4096
            and candidate == candidate.strip() and candidate != urls.get("admin")
            and not any(ord(c) < 32 or ord(c) == 127 for c in candidate)):
        try:
            parsed = urlparse(validate_public_https_url(candidate))
            host = (parsed.hostname or "").lower()
            if (not parsed.username and not parsed.password and not parsed.fragment
                    and parsed.port in (None, 443) and "." in host
                    and not host.endswith((".localhost", ".local", ".internal", ".test"))
                    and host != "s.salla.sa"):
                link = candidate
        except ValueError:
            pass
    raw_status = product.get("status")
    status = raw_status if isinstance(raw_status, str) else None
    images = product.get("images")
    has_images = bool(images) if isinstance(images, list) else None
    return {
        "product_url": link,
        "provider_status": status,
        "status_is_live": live,
        "has_images": has_images,
        # This is catalogue evidence only, not a public HTTP probe, stock
        # guarantee, policy check, or proof an ad was approved.
        "ready_to_share": bool(live and status == "sale" and has_images and link),
    }


def details_current(row):
    if row.get("details_loaded") is not True:
        return False
    def stamp(value):
        if isinstance(value, str):
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if not isinstance(value, datetime):
            raise ValueError("missing_detail_timestamp")
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
    try:
        detailed = stamp(row.get("details_synced_at"))
        published = row.get("last_control_center_publish_at")
        projection = row.get("mcp_product_projection") or {}
        if isinstance(projection, dict) and projection.get("observed_at"):
            if detailed < stamp(projection["observed_at"]):
                return False
        return not published or detailed >= stamp(published)
    except (TypeError, ValueError):
        return False


def provider_page(response, *, page, limit):
    rows = response.get("data")
    if not isinstance(rows, list) or len(rows) > 2000:
        fail("invalid_provider_page", 502)
    pagination = response.get("pagination") or {}
    if not isinstance(pagination, dict):
        fail("invalid_provider_page", 502)
    last = pagination.get("totalPages", pagination.get("total_pages", pagination.get("last_page")))
    total = pagination.get("total")
    known_last = type(last) is int and last >= 0
    # Without explicit pagination, a full page is not proof of completeness.
    more = page < last if known_last else len(rows) >= limit
    return {"items": rows, "page": page, "limit": limit, "total": total if type(total) is int else None,
            "next_page": page + 1 if more else None, "complete": not more, "pagination_verified": known_last}


async def invoke(db, name, principal, arguments):
    actor = await resolve_actor(db, principal, write=name in WRITE_NAMES)
    owner = actor["id"]
    now = datetime.now(timezone.utc).isoformat()
    if name in {"mezan_product_upload_file_image", "mezan_product_file_image_receipt"}:
        from . import products_file_upload
        await require_provider_scope(db, owner, {"products.read_write"} if name == "mezan_product_upload_file_image" else {"products.read", "products.read_write"})
        if name == "mezan_product_upload_file_image":
            return await products_file_upload.upload(db, actor, dict(arguments))
        return await products_file_upload.receipt(db, actor, dict(arguments))
    if name in {"mezan_product_preview", "mezan_product_option_values_preview", "mezan_product_option_manage_preview", "mezan_product_execute", "mezan_product_proposal", "mezan_product_reconcile"}:
        from . import products_write
        if name == "mezan_product_preview":
            return await products_write.preview(db, actor, dict(arguments))
        if name == "mezan_product_option_values_preview":
            from .products_contract import OptionValuesPreview
            body = OptionValuesPreview.model_validate(dict(arguments))
            return await products_write.preview(db, actor, body.to_preview())
        if name == "mezan_product_option_manage_preview":
            from .products_contract import OptionManagementPreview
            body = OptionManagementPreview.model_validate(dict(arguments))
            return await products_write.preview(db, actor, body.to_preview())
        if name == "mezan_product_execute":
            return await products_write.execute(db, actor, arguments["proposal_id"], arguments["confirmation_digest"])
        if name == "mezan_product_reconcile":
            return await products_write.reconcile(db, actor, arguments["proposal_id"])
        return await products_write.get_proposal(db, actor, arguments["proposal_id"])
    if name == "mezan_products_capabilities":
        integration = await db.salla_integrations.find_one({"user_id": owner}, {"_id": 0, "status": 1, "scope": 1}) or {}
        from product_creation_routes import ProductCreationDraftRequest
        from .products_contract import ContentChanges
        try:
            await resolve_actor(db, principal, write=True)
            writes_available = True
        except HTTPException:
            writes_available = False
        return {"source": "mezan_native_products", "observed_at": now, "owner_bound": True,
                "writes_available": writes_available,
                "salla_connected": integration.get("status") == "connected", "provider_scopes": integration.get("scope", []),
                "create_fields": list(ProductCreationDraftRequest.model_fields), "update_fields": list(ContentChanges.model_fields),
                "creation_weight_unit": "kg", "edit_weight_units": ["kg", "g"], "currency": "SAR",
                "creation_options": ["choice", "text"], "option_conditions": True,
                "option_values_preview_tool": "mezan_product_option_values_preview",
                "option_management_preview_tool": "mezan_product_option_manage_preview",
                "option_price_additions": {"service_products": "option_value_prices", "physical_products": "variant_update_after_creation"},
                "photos": {"create_limit": 20, "edit_limit": 10, "input": "public_https_urls_or_chatgpt_file_attachment", "exactly_one_main_on_edit": True, "chatgpt_upload_tool": "mezan_product_upload_file_image", "chatgpt_upload_status_tool": "mezan_product_file_image_receipt"},
                "sale_price_and_schedule": True, "visibility": ["sale", "hidden", "out"],
                "special_offer_types": ["buy_x_get_y"], "stock_updates": False, "accounting_cost_updates": False,
                "native_creation": "A Mezan draft publishes to connected Salla and is then projected back into the Mezan catalogue.",
                "inventory_policy": "The existing native product inventory policy remains authoritative; product creation does not record a stock receipt.",
                "publication": "A saved draft is not published. Execution and provider read-back determine final state."}
    if name == "mezan_search_products":
        query = {"user_id": owner, "archived": {"$ne": True}}
        literal = arguments.get("query", "").strip()
        if literal:
            query["$or"] = [{field: {"$regex": re.escape(literal), "$options": "i"}} for field in ("name", "sku", "barcode", "salla_product_id", "mezan_product_id")]
        status = arguments.get("status", "all")
        if status != "all":
            query["status"] = {"$in": {"sale": ["sale", "active"], "hidden": ["hidden", "inactive"], "out": ["out", "out_of_stock"]}[status]}
        if arguments.get("category_id"):
            category = arguments["category_id"]
            query["categories.id"] = {"$in": [category, int(category)]}
        offset, limit = arguments.get("offset", 0), arguments.get("limit", 25)
        total = await db[PRODUCTS].count_documents(query)
        fields = {key: 1 for key in ("mezan_product_id", "salla_product_id", "name", "sku", "barcode", "price", "sale_price", "currency", "status", "main_image", "categories", "quantity", "unlimited_quantity", "last_synced_at", "source_updated_at")}
        fields["_id"] = 0
        rows = await db[PRODUCTS].find(query, fields).sort([("source_updated_at", -1), ("salla_product_id", 1)]).skip(offset).limit(limit).to_list(length=limit)
        more = offset + len(rows) < total
        return {"items": rows, "matches_total": total, "offset": offset, "next_offset": offset + len(rows) if more else None,
                "complete": not more, "source": "mezan_saved_catalogue", "observed_at": now, "live_provider_read": False}
    from salla_integration.service import call_salla
    if name in {"mezan_get_product", "mezan_product_variants"}:
        row = await get_local_product(db, owner, arguments["product_id"])
        sid = str(row.get("salla_product_id") or "")
        if not re.fullmatch(r"[0-9]{1,30}", sid):
            fail("salla_product_identity_missing")
        if name == "mezan_get_product":
            source = arguments.get("source", "mezan")
            if source == "salla":
                await require_provider_scope(db, owner, {"products.read", "products.read_write"})
                response = await call_salla(db, owner, "GET", f"/products/{sid}")
                remote = response.get("data")
                if not isinstance(remote, dict) or str(remote.get("id")) != sid:
                    fail("provider_identity_mismatch", 502)
                product = public_product(remote)
            else:
                product = public_product(row)
            return {"product": product, "storefront": product_storefront(product, live=source == "salla"),
                    "source": "salla_live" if source == "salla" else "mezan_saved_catalogue", "observed_at": now,
                    "details_complete": source == "salla" or details_current(row),
                    "embedded_variants_complete": False, "variants_tool": "mezan_product_variants"}
        await require_provider_scope(db, owner, {"products.read", "products.read_write"})
        page, limit = arguments.get("page", 1), arguments.get("limit", 25)
        response = await call_salla(db, owner, "GET", f"/products/{sid}/variants", params={"page": page, "per_page": limit})
        return {**provider_page(response, page=page, limit=limit), "product_id": sid, "source": "salla_live", "observed_at": now}
    page, limit = arguments.get("page", 1), arguments.get("limit", 25)
    if name == "mezan_product_categories":
        await require_provider_scope(db, owner, {"categories.read", "categories.read_write"})
        response = await call_salla(db, owner, "GET", "/categories", params={"page": page, "per_page": limit, "with": "items"})
    elif name == "mezan_product_offers":
        await require_provider_scope(db, owner, {"specialoffers.read", "specialoffers.read_write"})
        offer_id = arguments.get("offer_id")
        if offer_id:
            response = await call_salla(db, owner, "GET", f"/specialoffers/{offer_id}")
            value = response.get("data")
            if not isinstance(value, dict) or str(value.get("id")) != offer_id:
                fail("provider_identity_mismatch", 502)
            return {"offer": value, "source": "salla_live", "observed_at": now}
        response = await call_salla(db, owner, "GET", "/specialoffers", params={"page": page, "per_page": limit})
    else:
        fail("unknown_tool", 422)
    return {**provider_page(response, page=page, limit=limit), "source": "salla_live", "observed_at": now}
