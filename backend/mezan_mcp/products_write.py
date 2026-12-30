"""Product actions through the existing Mezan draft and publishing workflows.

The OAuth adapter supplies a live, owner-bound user. These functions never
accept a merchant identity, provider credential, HTTP path or arbitrary query.
Preparing a proposal only writes Mezan drafts; provider changes are made by the
native publishers after the exact proposal, draft and before-state agree.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from salla_integration.service import call_salla


PROPOSALS = "mezan_mcp_product_proposals_v1"
FENCES = "mezan_mcp_product_execution_fences_v1"
PROPOSAL_LIFETIME = timedelta(minutes=30)
MAX_PROPOSAL_BYTES = 192 * 1024


def _now():
    return datetime.now(timezone.utc)


def _fail(code, status=409):
    raise HTTPException(status, {"code": "product_mcp_" + code})


def _owner(user):
    # The gateway resolves OAuth and reloads the actor. Keep a second explicit
    # native boundary so these helpers cannot turn a staff dict into an owner.
    if (not isinstance(user, dict) or user.get("role") != "owner"
            or not isinstance(user.get("id"), str) or not user["id"]
            or user.get("disabled") is True or user.get("is_active") is False
            or user.get("deleted_at")):
        _fail("owner_required", 403)
    return user["id"]


def _json(value):
    def convert(item):
        if isinstance(item, datetime):
            aware = item if item.tzinfo else item.replace(tzinfo=timezone.utc)
            return aware.astimezone(timezone.utc).isoformat()
        raise TypeError("unsupported_product_proposal_value")
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False, default=convert)


def _hash(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _datetime(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _row_id(owner, key):
    return _hash([owner, key])


def _public(row):
    fields = ("proposal_id", "action", "status", "product_id", "salla_product_id",
              "draft_id", "planned", "before", "confirmation_digest",
              "created_at", "expires_at", "completed_at", "verified",
              "verification", "validation", "error_code", "product_url", "provider_id", "reconciliation_required",
              "provider_verified", "local_projection_pending", "local_projection_updated", "last_observation",
              "manual_recovery_required", "effects")
    result = {key: row[key] for key in fields if key in row}
    result["provider_write_attempted"] = row.get("provider_write_started", False)
    result["safe_to_retry_execute"] = row.get("status") == "ready"
    return json.loads(_json(result))


def _routes(db, user, kind):
    async def current_user():
        return user
    if kind == "create":
        from product_creation_routes import make_product_creation_router
        router = make_product_creation_router(db, current_user)
    elif kind == "update":
        # These are the same idempotent installers used by the application.
        # Importing the monolithic server would start unrelated services.
        from product_sale_schedule_support import install_product_sale_schedule_support
        from product_category_publish_support import install_product_category_publish_support
        import product_control_center_routes as control
        if not getattr(control.call_salla, "_mezan_product_publish_support_v3", False):
            install_product_sale_schedule_support()
            install_product_category_publish_support()
        router = control.make_product_control_center_router(db, current_user)
    elif kind == "media":
        from product_media_draft_routes import make_product_media_draft_router
        router = make_product_media_draft_router(db, current_user)
    else:
        _fail("action_invalid", 422)
    return {route.endpoint.__name__: route.endpoint for route in router.routes}


def _unwrap(response):
    data = response.get("data") if isinstance(response, dict) else None
    if not isinstance(data, dict) or not str(data.get("id") or ""):
        _fail("provider_product_unavailable", 502)
    return data


async def _local_product(db, owner, product_id):
    from product_v2_routes import PRODUCTS
    result = await db[PRODUCTS].find_one({"user_id": owner,
        "archived": {"$ne": True}, "$or": [{"id": product_id},
        {"mezan_product_id": product_id}, {"salla_product_id": product_id}]},
        {"_id": 0, "id": 1, "mezan_product_id": 1, "salla_product_id": 1, "images": 1})
    if not result or not re.fullmatch(r"[0-9]{1,30}", str(result.get("salla_product_id") or "")):
        _fail("product_not_found", 404)
    return result


async def _remote(db, owner, product_id):
    if not re.fullmatch(r"[0-9]{1,30}", str(product_id)):
        _fail("product_id_invalid", 422)
    raw = _unwrap(await call_salla(db, owner, "GET", f"/products/{product_id}"))
    if str(raw["id"]) != str(product_id):
        _fail("provider_product_identity_mismatch", 502)
    return raw


_SNAPSHOT_FIELDS = frozenset({"id", "name", "sku", "description", "short_description",
    "subtitle", "price", "regular_price", "sale_price", "sale_start", "sale_end",
    "sale_starts_at", "sale_ends_at", "status", "weight", "weight_type", "barcode",
    "categories", "brand", "gtin", "metadata", "promotion", "metadata_title", "metadata_description", "seo", "options",
    "variants", "skus", "images", "custom_fields", "slug", "url"})


def _snapshot(raw):
    return {key: raw[key] for key in _SNAPSHOT_FIELDS if key in raw}


def _native_content(action, draft):
    if action == "create":
        from product_creation_routes import creation_content_snapshot
        return creation_content_snapshot(draft)
    if action == "update":
        return {"changes": draft.get("changes") or {}}
    return {"images": draft.get("images") or [], "before_images": draft.get("before_images") or []}


async def _native_draft(db, owner, row):
    from product_creation_routes import DRAFTS as CREATION_DRAFTS
    from product_control_center_routes import DRAFTS as CHANGE_DRAFTS
    from product_media_draft_routes import MEDIA_DRAFTS
    collection = {"create": CREATION_DRAFTS, "update": CHANGE_DRAFTS, "media": MEDIA_DRAFTS}[row["action"]]
    draft = await db[collection].find_one({"id": row["draft_id"], "user_id": owner}, {"_id": 0})
    if not draft:
        _fail("native_draft_missing", 404)
    if row["action"] != "create" and str(draft.get("salla_product_id")) != row["salla_product_id"]:
        _fail("native_draft_identity_mismatch")
    return draft


def _media_ids(raw):
    return {str(image["id"]) for image in raw.get("images", [])
            if isinstance(image, dict) and image.get("id") is not None}


def _check_media_identity(images, raw):
    known = _media_ids(raw)
    if any(str(image["id"]) not in known for image in images if image.get("id")):
        _fail("image_not_owned_by_product", 422)


def _error_code(exc, fallback="provider_outcome_unknown"):
    # Keep provider errors and any embedded credentials out of MCP records.
    if isinstance(exc, HTTPException) and isinstance(exc.detail, dict):
        code = exc.detail.get("code")
        if isinstance(code, str) and re.fullmatch(r"[a-z][a-z0-9_]{1,100}", code):
            return code
    return "product_mcp_" + fallback


async def preview(db, actor_user, arguments):
    """Save one immutable proposal and native draft, without a provider write."""
    from .products_contract import Preview
    from product_creation_routes import ProductCreationDraftRequest
    owner = _owner(actor_user)
    body = Preview.model_validate(dict(arguments))
    await db[PROPOSALS].create_index([("user_id", 1), ("proposal_id", 1)],
        unique=True, name="uq_product_mcp_owner_proposal_v1")
    values = body.model_dump(mode="json", exclude_none=True)
    # Preserve explicit nulls on updates (for example removing sale dates).
    if body.action == "update":
        changes = body.changes
        values["changes"] = changes.model_dump(mode="json", exclude_unset=True) if hasattr(changes, "model_dump") else dict(changes)
    key = values.pop("idempotency_key")
    fingerprint = _hash(values)
    identity = _row_id(owner, key)
    existing = await db[PROPOSALS].find_one({"_id": identity, "user_id": owner})
    if existing:
        if existing["request_fingerprint"] != fingerprint:
            _fail("idempotency_conflict")
        return _public(existing)
    now = _now()
    row = {"_id": identity, "proposal_id": uuid.uuid4().hex, "user_id": owner,
           "request_fingerprint": fingerprint, "request": values,
           "action": values["action"], "status": "preparing", "created_at": now,
           "expires_at": now + PROPOSAL_LIFETIME, "verified": False,
           "provider_write_started": False}
    try:
        await db[PROPOSALS].insert_one(dict(row))
    except DuplicateKeyError:
        existing = await db[PROPOSALS].find_one({"_id": identity, "user_id": owner})
        if not existing or existing["request_fingerprint"] != fingerprint:
            _fail("idempotency_conflict")
        return _public(existing)
    try:
        action = values["action"]
        routes = _routes(db, actor_user, action) if action != "provider" else None
        before = None
        if action == "provider":
            from . import products_provider
            plan = await products_provider.prepare(db, actor_user, values["operation"])
            if not isinstance(plan.get("resource_key"), str) or not plan["resource_key"]:
                _fail("provider_plan_invalid", 502)
            before = plan.get("before")
            planned = plan.get("planned", values["operation"])
            row.update(provider_plan=plan, planned=planned, native_fingerprint=_hash(plan),
                       before=before, before_fingerprint=_hash(before), status="ready", effects=plan.get("effects") or {})
            row["confirmation_digest"] = _hash([owner, row["proposal_id"], action,
                row["native_fingerprint"], row["before_fingerprint"], row["expires_at"]])
            if len(_json(row).encode("utf-8")) > MAX_PROPOSAL_BYTES:
                _fail("proposal_too_large", 422)
            await db[PROPOSALS].update_one({"_id": identity, "user_id": owner, "status": "preparing"},
                {"$set": {key: value for key, value in row.items() if key != "_id"}})
            return _public(row)
        elif action == "create":
            product = values["product"]
            saved = await routes["create_draft"](ProductCreationDraftRequest.model_validate(product), actor_user)
        else:
            local = await _local_product(db, owner, values["product_id"])
            row.update(product_id=values["product_id"], salla_product_id=str(local["salla_product_id"]))
            raw = await _remote(db, owner, row["salla_product_id"])
            before = _snapshot(raw)
            if action == "update":
                changes = values["changes"]
                regular = _money(changes.get("price", raw.get("regular_price", raw.get("price"))))
                if regular is None and "price" not in changes:
                    from .products_provider import _number
                    from product_control_center_routes import _price_snapshot
                    # Qualify new fallback evidence before reusing native selection.
                    # Existing accepted paths and sale-price parsing stay unchanged.
                    fallback = _number(raw.get("price"))
                    if fallback is not None and _price_snapshot(raw)["price"] == fallback:
                        _hash(before)
                        regular = fallback
                sale = _money(changes.get("sale_price", raw.get("sale_price")))
                if ("sale_price" in changes or "price" in changes) and sale not in (None, 0):
                    if regular is None or sale >= regular:
                        _fail("sale_price_must_be_below_price", 422)
                saved = await routes["save_draft"](row["product_id"],
                    {"changes": values["changes"], "source": "chatgpt_mcp",
                     "reason": "Owner-requested product change through the Mezan app"}, actor_user)
            else:
                _check_media_identity(values["media"], raw)
                _check_media_identity(local.get("images") or [], raw)
                saved = await routes["save_media_draft"](row["product_id"],
                    {"images": values["media"], "reason": "Owner-requested media change through the Mezan app"}, actor_user)
        native = saved["draft"]
        row["draft_id"] = native["id"]
        # Persist linkage immediately so an interrupted preparation has an
        # inspectable native draft instead of inviting duplicate creation.
        await db[PROPOSALS].update_one({"_id": identity, "user_id": owner, "status": "preparing"},
            {"$set": {"draft_id": native["id"], **({"product_id": row["product_id"],
                "salla_product_id": row["salla_product_id"]} if action != "create" else {})}})
        validation = None
        if action == "create":
            native_preview = await routes["preview_draft"](native["id"], actor_user)
            validation = native_preview.get("validation") or {}
        planned = _native_content(action, native)
        row.update(planned=planned, native_fingerprint=_hash(planned), before=before,
                   before_fingerprint=_hash(before), status="ready")
        if validation is not None:
            row["validation"] = validation
        if validation is not None and validation.get("valid") is not True:
            row["status"] = "blocked"
        else:
            row["confirmation_digest"] = _hash([owner, row["proposal_id"], action,
                row.get("salla_product_id"), native["id"], row["native_fingerprint"],
                row["before_fingerprint"], row["expires_at"]])
        if len(_json(row).encode("utf-8")) > MAX_PROPOSAL_BYTES:
            _fail("proposal_too_large", 422)
        await db[PROPOSALS].update_one({"_id": identity, "user_id": owner, "status": "preparing"},
            {"$set": {key: value for key, value in row.items() if key != "_id"}})
        return _public(row)
    except Exception as exc:
        await db[PROPOSALS].update_one({"_id": identity, "user_id": owner, "status": "preparing"},
            {"$set": {"status": "preparation_failed", "error_code": _error_code(exc, "preparation_failed")}})
        raise


async def _load(db, owner, proposal_id):
    if not isinstance(proposal_id, str) or not re.fullmatch(r"[a-f0-9]{32}", proposal_id):
        _fail("proposal_id_invalid", 422)
    row = await db[PROPOSALS].find_one({"proposal_id": proposal_id, "user_id": owner})
    if not row:
        _fail("proposal_not_found", 404)
    return row


async def get_proposal(db, actor_user, proposal_id):
    return _public(await _load(db, _owner(actor_user), proposal_id))


def _fence_id(owner, row):
    if row["action"] == "provider":
        # The same product lock covers native content/media and provider option
        # or SKU operations, so different tool families cannot race each other.
        return _hash([owner, *row["provider_plan"]["resource_key"].split(":", 1)])
    target = ("sku", row["planned"]["product"]["sku"]) if row["action"] == "create" else ("product", row["salla_product_id"])
    return _hash([owner, *target])


async def _release_fence(db, owner, row):
    await db[FENCES].delete_one({"_id": _fence_id(owner, row), "user_id": owner,
                                "proposal_id": row["proposal_id"]})


def _money(value):
    if isinstance(value, dict):
        return _money(value.get("amount", value.get("value")))
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def _same(expected, actual):
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(key in actual and _same(value, actual[key]) for key, value in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and len(expected) == len(actual) and all(_same(a, b) for a, b in zip(expected, actual))
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        number = _money(actual)
        return number is not None and abs(float(expected) - number) <= 0.00001
    if isinstance(expected, bool):
        return actual is expected or (type(actual) is int and actual == int(expected))
    return expected == actual


def _date_same(expected, actual):
    if expected in (None, ""):
        return actual in (None, "")
    if isinstance(actual, dict):
        actual = actual.get("date")
    try:
        return _datetime(expected) == _datetime(actual)
    except (ValueError, TypeError, AttributeError):
        return expected == actual


def _content_errors(changes, raw):
    """Compare every requested field, retaining provider-added attributes."""
    errors = []
    for key, value in changes.items():
        if key == "weight_type":
            continue  # Weight comparison converts both units below.
        if key == "price":
            actual = raw.get("regular_price", raw.get("price"))
        elif key == "short_description":
            actual = raw.get("subtitle", (raw.get("promotion") or {}).get("sub_title", raw.get(key)))
        elif key == "seo":
            metadata = raw.get("metadata") or raw.get("seo") or {}
            actual = {"title": metadata.get("title", raw.get("metadata_title")),
                      "description": metadata.get("description", raw.get("metadata_description"))}
        elif key == "barcode":
            actual = raw.get("gtin", raw.get("barcode"))
        elif key == "brand":
            actual = raw.get("brand_id", raw.get("brand"))
            if isinstance(actual, dict):
                actual = actual.get("id")
        elif key == "categories":
            actual = [int(item["id"] if isinstance(item, dict) else item) for item in raw.get(key, [])]
            if sorted(actual) == sorted(value):
                continue
        elif key == "status":
            from product_category_publish_support import normalize_salla_status
            actual = normalize_salla_status(raw.get(key)) if raw.get(key) else None
            value = normalize_salla_status(value)
        elif key in {"sale_starts_at", "sale_ends_at"}:
            actual = raw.get("sale_start" if key == "sale_starts_at" else "sale_end", raw.get(key))
            if _date_same(value, actual):
                continue
            errors.append(key)
            continue
        elif key == "sale_price" and value is None:
            if raw.get(key) is None or _money(raw[key]) == 0:
                continue
            actual = raw.get(key)
        elif key == "weight":
            actual = _money(raw.get("weight"))
            expected = _money(value)
            if raw.get("weight_type") == "g" and actual is not None:
                actual /= 1000
            if changes.get("weight_type") == "g" and expected is not None:
                expected /= 1000
            value = expected
        elif key == "variants":
            actual = raw.get("variants", raw.get("skus"))
        else:
            actual = raw.get(key)
        if key in {"description", "short_description", "barcode"} and value is None and actual in (None, ""):
            continue
        if not _same(value, actual):
            errors.append(key)
    return errors


def _media_errors(planned, raw, native):
    actual = raw.get("images")
    if not isinstance(actual, list) or len(actual) != len(planned):
        return ["images"]
    published = native.get("published_images") or []
    if len(published) != len(planned):
        # A partial media response cannot prove which CDN image came from a new
        # external URL. Do not equate a same-sized array with a verified upload.
        return ["images.identity_unverified"]
    by_id = {str(image.get("id")): image for image in actual if isinstance(image, dict)}
    errors = []
    for index, (expected, saved) in enumerate(zip(planned, published), 1):
        image_id = str(saved.get("id") or "")
        image = by_id.get(image_id)
        if not image or (expected.get("id") and str(expected["id"]) != image_id):
            errors.append("images.identity")
            continue
        actual_alt = image.get("alt", image.get("alt_seo"))
        if actual_alt is None:
            actual_alt = ""
        if (actual_alt != expected.get("alt", "")
                or (image.get("main", image.get("default", image.get("is_main", False))) in (True, 1, "true", "1")) != bool(expected.get("is_main"))
                or int(image.get("sort") or 0) != index):
            errors.append("images.metadata")
    return sorted(set(errors))


async def _verify(db, owner, row, native):
    product_id = row.get("salla_product_id") or str(native.get("salla_product_id") or "")
    if not product_id:
        # A timed-out create can be found through its exact SKU. This path is
        # read-only and never calls the native publisher's resume operation.
        if row["action"] != "create":
            return {"verified": False, "mismatched_fields": ["product.identity"]}
        sku = row["planned"]["product"]["sku"]
        response = await call_salla(db, owner, "GET", f"/products/sku/{quote(sku, safe='')}")
        data = response.get("data") if isinstance(response, dict) else None
        if not isinstance(data, dict) or str(data.get("sku") or "").upper() != sku.upper() or not data.get("id"):
            return {"verified": False, "mismatched_fields": ["product.identity"]}
        product_id = str(data["id"])
    raw = await _remote(db, owner, product_id)
    if row["action"] == "create":
        from product_creation_routes import creation_verification_errors
        # The saved proposal is the approved content. A reloaded native draft
        # cannot redefine that approval if another writer has changed it.
        errors = creation_verification_errors(row["planned"]["product"], raw, include_fields=True)
        # A full native publication also persists the Mezan catalogue. A lost
        # response alone cannot justify claiming the end-to-end result exists.
        from product_v2_routes import PRODUCTS
        projected = await db[PRODUCTS].find_one({"user_id": owner, "salla_product_id": product_id,
            "created_from_mezan_draft_id": row["draft_id"]}, {"_id": 1})
        if not projected:
            errors.append("mezan_projection")
    elif row["action"] == "update":
        errors = _content_errors(row["planned"]["changes"], raw)
    else:
        errors = _media_errors(row["planned"]["images"], raw, native)
    if native.get("status") not in {"published", "published_unverified"}:
        errors.append("native_publication_incomplete")
    return {"verified": not errors, "mismatched_fields": sorted(set(errors)),
            "salla_product_id": product_id,
            "product_url": raw.get("url") or (raw.get("urls") or {}).get("customer"),
            "observed_at": _now().isoformat()}


async def _project_provider_product(db, owner, row, verification):
    """Refresh only the affected product section, preserving costs and stock.

    A product detail response need not contain the complete variant collection.
    A single variant change therefore merges that exact ID into the saved list;
    it never replaces the whole list with an incomplete provider page.
    """
    from . import products_provider
    from product_v2_routes import PRODUCTS
    from product_v2_details_routes import _normalize_options, _normalize_variants
    from product_category_variant_support import enrich_product_patch
    from report_option_identity import retain_option_identity_labels

    plan = row["provider_plan"]
    product_id = plan.get("parent_product_id")
    if not product_id:
        return False
    raw = _unwrap(await products_provider.call_salla(db, owner, "GET", f"/products/{product_id}"))
    if len(_json(raw).encode("utf-8")) > 1024 * 1024:
        _fail("projection_response_limit", 422)
    if str(raw["id"]) != product_id:
        _fail("projection_product_identity_mismatch", 502)
    local = await db[PRODUCTS].find_one({"user_id": owner, "salla_product_id": product_id}, {"_id": 0})
    if not local:
        _fail("projection_product_missing", 404)
    operation = plan["operation"]
    kind = operation["kind"]
    patch = {}
    match = {"user_id": owner, "salla_product_id": product_id}
    if kind.startswith("option_"):
        options_raw = raw.get("options")
        if (not isinstance(options_raw, list) or len(options_raw) > 2000
                or any(not isinstance(item, dict) or not item.get("id") for item in options_raw)
                or (type(raw.get("options_count")) is int and raw["options_count"] != len(options_raw))):
            _fail("projection_options_incomplete")
        affected = next((item for item in options_raw if str(item.get("id")) == str(verification.get("provider_id"))), None)
        if kind == "option_delete":
            if affected is not None:
                _fail("projection_provider_changed")
        elif affected is None or products_provider._fingerprint(products_provider._option(affected)) != products_provider._fingerprint(verification.get("resource")):
            _fail("projection_provider_changed")
        normalized = _normalize_options(options_raw)
        old_options = {str(item.get("id")): item for item in local.get("options") or [] if isinstance(item, dict)}
        selected = []
        option_fields = {"id", "name", "type", "required", "description", "display_type", "visibility",
            "visibility_condition_option", "visibility_condition_value", "visibility_condition_type"}
        value_fields = {"id", "name", "price", "additional_price", "price_source_field", "sku", "barcode", "image"}
        for normalized_option, source in zip(normalized, options_raw):
            old = old_options.get(normalized_option["id"], {})
            option = {**old, **{key: value for key, value in normalized_option.items() if key in option_fields}}
            option.update({key: source[key] for key in option_fields - {"id", "required"} if key in source})
            old_values = {str(item.get("id")): item for item in old.get("values") or [] if isinstance(item, dict)}
            values = []
            for normalized_value in normalized_option["values"]:
                value = {**old_values.get(normalized_value["id"], {}),
                         **{key: item for key, item in normalized_value.items() if key in value_fields and item is not None}}
                source_value = next((item for item in source.get("values") or [] if isinstance(item, dict) and str(item.get("id")) == normalized_value["id"]), {})
                value.update({key: source_value[key] for key in ("display_value", "is_default") if key in source_value})
                values.append(value)
            option["values"] = values
            selected.append(option)
        patch.update(options=selected, options_count=len(selected))
        retain_option_identity_labels(local, patch)
        match["options"] = local["options"] if "options" in local else {"$exists": False}
        sections = ["options"]
    else:
        variant_id = str(verification.get("provider_id") or "")
        resource = verification.get("resource") or {}
        variants = local.get("variants") or []
        if not isinstance(variants, list) or len(variants) > 2000:
            _fail("projection_variants_limit", 422)
        found_raw = None
        for key in ("variants", "skus", "product_variants"):
            items = raw.get(key)
            if isinstance(items, list):
                found_raw = next((item for item in items if isinstance(item, dict) and str(item.get("id")) == variant_id), None)
                if found_raw is not None:
                    break
        if found_raw is not None:
            if not products_provider._matches(operation["changes"], products_provider._variant(found_raw)):
                _fail("projection_provider_changed")
            resource = products_provider._variant(found_raw)
        normalized = _normalize_variants([resource])[0]
        allowed = {"id", "name", "sku", "barcode", "price", "sale_price", "image", "selections"}
        selected = {key: value for key, value in normalized.items() if key in allowed and value is not None}
        if not any(key in resource for key in ("options", "values", "attributes")):
            selected.pop("selections", None)
        selected.update({key: resource[key] for key in ("weight", "weight_type", "mpn", "gtin", "related_option_values") if key in resource})
        # Retain the same category/selection-label enrichment used by detail
        # refresh, without importing its cost or inventory projection fields.
        enriched = enrich_product_patch({**raw, "variants": [resource]}, {"options": local.get("options") or [], "variants": [selected]})
        selected = enriched["variants"][0]
        updated = []
        seen = False
        for old in variants:
            if isinstance(old, dict) and str(old.get("id")) == variant_id:
                updated.append({**old, **selected})
                seen = True
            else:
                updated.append(old)
        if not seen:
            updated.append(selected)
        patch["variants"] = updated
        match["variants"] = local["variants"] if "variants" in local else {"$exists": False}
        sections = ["variant:" + variant_id]
    patch["mcp_product_projection"] = {"observed_at": _now().isoformat(), "sections": sections,
                                        "full_product_refresh": False, "proposal_id": row["proposal_id"]}
    patch["updated_at"] = _now()
    result = await db[PRODUCTS].update_one(match, {"$set": patch})
    if result.matched_count != 1:
        _fail("projection_changed")
    return True


async def _finish(db, owner, row, verification):
    provider_verified = verification.get("verified") is True
    verified = provider_verified
    projection_pending = False
    projection_updated = False
    if verified and row["action"] == "provider" and row["provider_plan"].get("parent_product_id"):
        try:
            projection_updated = await _project_provider_product(db, owner, row, verification)
        except Exception:
            projection_pending, verified = True, False
    updates = {"status": "completed" if verified else "unverified", "verified": verified,
               "verification": verification, "reconciliation_required": not verified,
               "provider_verified": provider_verified,
               "local_projection_pending": projection_pending, "local_projection_updated": projection_updated,
               "manual_recovery_required": False, "completed_at": _now()}
    if projection_pending:
        updates.update(status="local_projection_pending", error_code="product_mcp_local_projection_pending")
    elif verified:
        updates["error_code"] = None
    for key in ("salla_product_id", "product_url", "provider_id"):
        if verification.get(key):
            updates[key] = verification[key]
    changed = await db[PROPOSALS].update_one({"_id": row["_id"], "user_id": owner,
        "status": {"$in": ["executing", "unknown", "unverified", "local_projection_pending"]}}, {"$set": updates})
    if changed.matched_count != 1:
        return _public(await _load(db, owner, row["proposal_id"]))
    row.update(updates)
    if verified:
        await _release_fence(db, owner, row)
    return _public(row)


async def execute(db, actor_user, proposal_id, confirmation_digest):
    """Publish only the exact, still-current proposal; never repeat a write."""
    from product_creation_routes import PUBLISH_CONFIRMATION, _require_salla_scope
    owner = _owner(actor_user)
    row = await _load(db, owner, proposal_id)
    if (not isinstance(confirmation_digest, str) or not re.fullmatch(r"[a-f0-9]{64}", confirmation_digest)
            or not hmac.compare_digest(confirmation_digest, row.get("confirmation_digest", ""))):
        _fail("confirmation_mismatch", 403)
    if row["status"] in {"completed", "unknown", "unverified", "local_projection_pending", "executing"}:
        return _public(row)
    if row["status"] != "ready":
        _fail("proposal_not_ready")
    if _now() >= _datetime(row["expires_at"]):
        _fail("proposal_expired")
    if row["action"] != "provider":
        native = await _native_draft(db, owner, row)
        if native.get("status") != "draft" or _hash(_native_content(row["action"], native)) != row["native_fingerprint"]:
            _fail("native_draft_changed")
    # A scope check is deliberately before the execution claim or approval.
    if row["action"] != "provider":
        await _require_salla_scope(db, owner)
    if row["action"] in {"update", "media"}:
        raw = await _remote(db, owner, row["salla_product_id"])
        if _hash(_snapshot(raw)) != row["before_fingerprint"]:
            _fail("product_changed")
        if row["action"] == "media":
            _check_media_identity(row["planned"]["images"], raw)
    fence_id = _fence_id(owner, row)
    try:
        await db[FENCES].insert_one({"_id": fence_id, "user_id": owner,
            "proposal_id": proposal_id, "created_at": _now()})
    except DuplicateKeyError:
        _fail("product_execution_busy")
    claimed = await db[PROPOSALS].find_one_and_update(
        {"_id": row["_id"], "user_id": owner, "status": "ready", "confirmation_digest": confirmation_digest},
        {"$set": {"status": "executing", "execution_started_at": _now()}}, return_document=True)
    if not claimed:
        await _release_fence(db, owner, row)
        return _public(await _load(db, owner, proposal_id))
    row = claimed
    started = False
    try:
        if row["action"] == "provider":
            from . import products_provider
            started = True
            await db[PROPOSALS].update_one({"_id": row["_id"], "user_id": owner, "status": "executing"},
                                           {"$set": {"provider_write_started": True}})
            row["provider_write_started"] = True
            result = await products_provider.execute(db, actor_user, row["provider_plan"])
            # Persist the exact created option/offer identity before any further
            # network call. A lost identity is never recovered by fuzzy names.
            await db[PROPOSALS].update_one({"_id": row["_id"], "user_id": owner, "status": "executing"},
                                           {"$set": {"execution_result": result}})
            row["execution_result"] = result
            verification = await products_provider.readback(db, actor_user, row["provider_plan"], result)
            return await _finish(db, owner, row, verification)
        routes = _routes(db, actor_user, row["action"])
        draft_id = row["draft_id"]
        # Recheck after acquiring the shared fence; competing MCP proposals
        # cannot publish while the original one holds it.
        native = await _native_draft(db, owner, row)
        if native.get("status") != "draft" or _hash(_native_content(row["action"], native)) != row["native_fingerprint"]:
            _fail("native_draft_changed")
        if row["action"] in {"update", "media"}:
            latest = await _remote(db, owner, row["salla_product_id"])
            if _hash(_snapshot(latest)) != row["before_fingerprint"]:
                _fail("product_changed")
        if row["action"] == "create":
            await routes["approve_draft"](draft_id, actor_user,
                expected_content_fingerprint=row["native_fingerprint"])
        elif row["action"] == "update":
            await routes["approve_draft"](row["product_id"], draft_id, actor_user)
        else:
            await routes["approve_media_draft"](row["product_id"], draft_id, actor_user)
        started = True
        await db[PROPOSALS].update_one({"_id": row["_id"], "user_id": owner, "status": "executing"},
                                       {"$set": {"provider_write_started": True}})
        row["provider_write_started"] = True
        if row["action"] == "create":
            await routes["publish_draft"](draft_id, {"confirmation": PUBLISH_CONFIRMATION,
                "expected_content_fingerprint": row["native_fingerprint"]}, actor_user)
        elif row["action"] == "update":
            await routes["publish_draft"](row["product_id"], draft_id, {"confirmation": "نشر التعديل إلى سلة"}, actor_user)
        else:
            await routes["publish_media_draft"](row["product_id"], draft_id, actor_user)
        native = await _native_draft(db, owner, row)
        return await _finish(db, owner, row, await _verify(db, owner, row, native))
    except Exception as exc:
        if row["action"] == "create" and _error_code(exc) in {
                "product_creation_content_changed", "product_creation_approval_changed",
                "product_creation_draft_not_approved", "product_creation_publish_in_progress",
                "product_creation_not_publishable", "salla_product_write_scope_required"}:
            started = False
            row["provider_write_started"] = False
        if (row["action"] == "provider" and "execution_result" not in row
                and _error_code(exc) in {
                    "products_mcp_provider_state_changed", "products_mcp_provider_scope_required",
                    "products_mcp_product_not_found", "products_mcp_provider_product_mismatch",
                    "products_mcp_provider_variant_mismatch", "products_mcp_provider_variant_not_in_product",
                    "products_mcp_provider_option_not_in_product", "products_mcp_provider_option_value_not_in_product",
                    "products_mcp_provider_option_condition_invalid", "products_mcp_provider_plan_invalid",
                    "products_mcp_provider_variant_sale_price_invalid", "products_mcp_provider_variant_weight_unit_unsupported",
                    "products_mcp_provider_read_failed", "products_mcp_provider_response_invalid",
                    "products_mcp_provider_physical_option_price_requires_variant",
                    "products_mcp_provider_option_display_values_required", "products_mcp_provider_option_image_not_in_product",
                    "products_mcp_provider_option_color_required",
                }):
            # These exact failures originate in execute's read-only preflight,
            # before its one mutation call. An acknowledged mutation is never
            # downgraded if a later readback happens to return the same code.
            started = False
            row["provider_write_started"] = False
        updates = {"status": "unknown" if started else "rejected", "verified": False,
                   "error_code": _error_code(exc), "reconciliation_required": started,
                   "provider_write_started": row.get("provider_write_started", False)}
        await db[PROPOSALS].update_one({"_id": row["_id"], "user_id": owner}, {"$set": updates})
        row.update(updates)
        if not started:
            await _release_fence(db, owner, row)
            raise
        # The provider may have accepted a request before an error/timeout.
        # Preserve the fence and return an inspectable uncertain result.
        return _public(row)


async def reconcile(db, actor_user, proposal_id):
    """Read and record evidence for an uncertain action; never retry it."""
    owner = _owner(actor_user)
    row = await _load(db, owner, proposal_id)
    if row["status"] == "completed":
        return _public(row)
    if row["status"] not in {"unknown", "unverified", "local_projection_pending", "executing"}:
        _fail("reconciliation_not_required")
    if row["status"] == "executing":
        await db[PROPOSALS].update_one({"_id": row["_id"], "user_id": owner, "status": "executing"},
            {"$set": {"manual_recovery_required": True,
                      "error_code": "product_mcp_execution_in_progress_or_interrupted"}})
    try:
        if row["action"] == "provider":
            from . import products_provider
            verification = await products_provider.readback(db, actor_user, row["provider_plan"], row.get("execution_result"))
        else:
            native = await _native_draft(db, owner, row)
            verification = await _verify(db, owner, row, native)
    except Exception as exc:
        await db[PROPOSALS].update_one({"_id": row["_id"], "user_id": owner},
            {"$set": {"error_code": _error_code(exc, "reconciliation_unavailable")}})
        return _public(await _load(db, owner, proposal_id))
    if row["status"] == "executing":
        # An observation cannot prove that another process has finished. Keep
        # the execution fence, and never convert elapsed time into authority to
        # resume a mutation or declare completion while a publisher may run.
        await db[PROPOSALS].update_one({"_id": row["_id"], "user_id": owner, "status": "executing"},
            {"$set": {"last_observation": verification, "manual_recovery_required": True,
                      "error_code": "product_mcp_execution_in_progress_or_interrupted"}})
        return _public(await _load(db, owner, proposal_id))
    return await _finish(db, owner, row, verification)
