"""Stage-one order review workflow.

This module owns only the review stage.  It deliberately does not create
preparation batches or move items into procurement/shipping.
"""
from __future__ import annotations

import hashlib
import asyncio
import json
import uuid
import httpx
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import DuplicateKeyError
from operational_atomic import operational_owner
from review_local_policy import LOCAL_COMPLETION_MODE

from order_engine.models import OrderDTO
from order_engine.repository import MongoOrderRepository
from order_engine.salla_refresh import refresh_order_from_salla
from order_engine.service import InvalidOrderCursorError, OrderNotFoundError, get_order, get_orders, list_orders
from order_item_engine.mapper import map_order_item_identities
from order_engine.product_image_enrichment import enrich_order_item_images
from order_engine.product_identity_enrichment import enrich_order_item_identity
from order_engine.recipient_enrichment import enrich_order_recipients
from order_tracking_notes import enforce_stage_instructions, instruction_banner
from product_inventory_rules import order_item_specifications
from order_review_operational_images import (
    OperationalImageInput, upload_operational_image, learned_operational_image,
    remember_operational_image, forget_unattached_image,
)
from salla_integration.auto_sync import schedule_salla_auto_sync
from salla_integration.service import SallaError, call_salla


WORKFLOWS = "order_review_workflows"
PREFERENCES = "product_option_image_preferences"
EVENTS = "order_review_events"
REVIEWED_STATUS_NAMES = {"تم المراجعة", "تمت المراجعة"}
REVIEW_COMPLETED_STAGES = {
    "reviewed",
    "in_progress",
    "assembly",
    "ready_to_ship",
    "completed",
    "delivering",
    "delivered",
}
PENDING_REVIEW_STATUS_KEYS = {
    "under review",
    "waiting review",
    "pending review",
    "بإنتظار المراجعة",
    "بانتظار المراجعة",
    "انتظار المراجعة",
}

_PERSONAL_OPTION_HINTS = (
    "اسم", "نقش", "كتابة", "رسالة", "اهداء", "إهداء", "تهنئة", "رقم الجوال",
    "name", "engraving", "inscription", "message", "gift message", "phone",
)
_VISUAL_OPTION_PREFIXES = (
    "لون", "اللون", "مقاس", "المقاس", "خامة", "الخامة", "مادة", "المادة",
    "color", "colour", "size", "material",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text(value: Any) -> str:
    return str(value or "").strip()


def _normalized(value: Any) -> str:
    return " ".join(_text(value).casefold().replace("_", " ").split())


def _is_pending_review_order(order: OrderDTO) -> bool:
    return any(
        _normalized(value) in PENDING_REVIEW_STATUS_KEYS
        for value in (order.status_native, order.status)
        if _text(value)
    )


async def _find_pending_review_order(
    db: Any,
    repository: MongoOrderRepository,
    *,
    user_id: str,
    order_number: str,
    local_only: bool = False,
) -> Optional[OrderDTO]:
    """Resolve one queue result globally without advancing its workflow.

    Exact search first refreshes the Salla snapshot so a new order can be found
    before the background ingestion cycle reaches it.  Auto-fulfillment is
    explicitly disabled because typing in a search box must remain read-only.
    """
    normalized_number = _text(order_number).lstrip("#").strip()
    if not normalized_number:
        return None

    if not local_only:
        await refresh_order_from_salla(
            db,
            user_id,
            normalized_number,
            force=False,
            minimum_fresh_seconds=30,
            allow_auto_fulfillment=False,
        )
    try:
        order = await get_order(
            repository,
            user_id=user_id,
            order_number=normalized_number,
        )
    except OrderNotFoundError:
        return None
    if not _is_pending_review_order(order):
        return None

    workflow = await db[WORKFLOWS].find_one(
        {"user_id": user_id, "order_number": normalized_number},
        {"_id": 0, "stage": 1},
    )
    if _text((workflow or {}).get("stage")) in REVIEW_COMPLETED_STAGES:
        return None
    enriched = await enrich_order_recipients(
        db,
        user_id=user_id,
        orders=[order],
    )
    return enriched[0] if enriched else order


def _is_personal_option(name: str) -> bool:
    normalized = _normalized(name)
    if any(normalized.startswith(prefix.casefold()) for prefix in _VISUAL_OPTION_PREFIXES):
        return False
    return any(hint.casefold() in normalized for hint in _PERSONAL_OPTION_HINTS)


def build_image_preference_identity(item: Any) -> tuple[str, str, dict[str, str]]:
    """Return stable catalogue key + option signature for learned images.

    Customer-specific text is excluded because it must not create a new image
    mapping for every engraving/name/message.
    """
    product_key = next(
        (
            f"{kind}:{_text(value)}"
            for kind, value in (
                ("variant", getattr(item, "variant_id", None)),
                ("product", getattr(item, "product_id", None)),
                ("parent", getattr(item, "parent_product_id", None)),
                ("sku", getattr(item, "sku", None)),
            )
            if _text(value)
        ),
        f"item:{_text(getattr(item, 'order_item_id', None))}",
    )

    option_values: dict[str, str] = {}
    for option in getattr(item, "options", None) or []:
        name = _text(getattr(option, "name", None))
        value = _text(getattr(option, "value", None))
        if name and value and not _is_personal_option(name):
            option_values[_normalized(name)] = _normalized(value)

    for name in ("color", "size", "material"):
        value = _text(getattr(item, name, None))
        if value:
            option_values.setdefault(name, _normalized(value))

    canonical = json.dumps(option_values, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    signature = hashlib.sha256(f"{product_key}|{canonical}".encode("utf-8")).hexdigest()
    return product_key, signature, option_values


APP_REVIEW_PERMISSIONS = {
    "app.role.manager",
    "app.page.pending_review",
    "app.page.reviewed_preparation",
}


def _mobile_app_permissions(user: Any) -> set[str]:
    if not isinstance(user, dict):
        return set()
    values: set[str] = set()
    for raw in (
        user.get("mobile_app_permissions"),
        user.get("app_permissions"),
    ):
        if isinstance(raw, (list, tuple, set)):
            values.update(_text(value) for value in raw if _text(value))
    access = user.get("mobile_app_access")
    if isinstance(access, dict):
        raw = access.get("permissions")
        if isinstance(raw, (list, tuple, set)):
            values.update(_text(value) for value in raw if _text(value))
    return values


def _can_review(user: Any) -> bool:
    if not isinstance(user, dict):
        return False
    role = _normalized(user.get("role"))
    if role == "owner" or user.get("is_owner") is True:
        return True

    # Native AMASI permissions are intentionally isolated from Mezan web
    # permissions. A native app manager, or an employee granted either review
    # page, may use review mutations without receiving orders.manage in Mezan.
    mobile_permissions = _mobile_app_permissions(user)
    if mobile_permissions.intersection(APP_REVIEW_PERMISSIONS):
        return True

    # Preserve the legacy web path for browser users and older integrations.
    if "orders.manage" in set(user.get("denied_permissions") or []):
        return False
    if role in {"admin", "operations"}:
        return True
    return "orders.manage" in set(user.get("extra_permissions") or [])


def _require_reviewer(user: Any) -> dict:
    if isinstance(user, dict) and user.get("_session_client") == "amasi_mobile" and user.get("_mobile_actor_id"):
        # current_user's native bridge has already checked the live app-page
        # permission. Preserve the employee actor; owner-scoped legacy read
        # models must not turn approval consent into the owner's identity.
        user = {
            "id": str(user["_mobile_actor_id"]), "created_by": user.get("_mobile_owner_id"),
            "name": user.get("_mobile_actor_name"), "role": "employee", "is_owner": False,
            "mobile_app_permissions": user.get("_mobile_app_permissions") or [],
            "_review_session": user.get("_review_session"), "_session_client": "amasi_mobile",
        }
    scope = user.get("_web_workspace_read") if isinstance(user, dict) else None
    if scope and scope[0] in {"fulfillment.overview", "fulfillment.reviewed", "fulfillment.reviewed_files"} and "orders.manage" not in (user.get("denied_permissions") or []):
        return user
    if not _can_review(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "order_review_permission_required", "message": "تحتاج صلاحية إدارة الطلبات لمراجعة الطلب."},
        )
    return user


def _merchant_user_id(user: dict[str, Any]) -> str:
    """Resolve the store data owner while preserving the employee actor id."""
    if _normalized(user.get("role")) == "owner" or user.get("is_owner") is True:
        return _text(user.get("id"))
    owner_id = _text(user.get("created_by"))
    if not owner_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "employee_store_not_linked",
                "message": "حساب الموظف غير مربوط بمالك المتجر؛ لا يمكن فتح بيانات الطلبات بأمان.",
            },
        )
    return owner_id


def _walk_dicts(value: Any):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk_dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_dicts(child)


def _reviewed_status_id(response: Any) -> Any:
    for row in _walk_dicts(response):
        if _text(row.get("name")) not in REVIEWED_STATUS_NAMES:
            continue
        status_id = row.get("id") or row.get("status_id")
        if status_id not in (None, ""):
            return int(status_id) if _text(status_id).isdigit() else status_id
    return None


class ReviewItemPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0)
    selected_image_url: Optional[str] = Field(default=None, max_length=3000)
    preparation_note: Optional[str] = Field(default=None, max_length=1200)
    internal_note: Optional[str] = Field(default=None, max_length=2000)


class ReviewSourceRefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0, strict=True)


class ReviewAttemptClosureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contract_version: int = Field(ge=2, le=2, strict=True)
    client_request_id: str = Field(min_length=36, max_length=36)
    merchant_id: str = Field(min_length=1, max_length=200)
    actor_id: str = Field(min_length=1, max_length=200)
    origin_session_ref: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")
    origin_session_epoch: int = Field(ge=1, le=1, strict=True)
    order_number: str = Field(min_length=1, max_length=200)
    approved_revision: int = Field(ge=0, strict=True)
    approval_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    approval_token_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class CompleteReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0)
    readback_contract_version: int = Field(default=1, ge=1, le=2)
    client_request_id: Optional[str] = Field(default=None, max_length=36)
    approval_token: Optional[str] = Field(default=None, max_length=2048)
    reapprove_operation_id: Optional[str] = Field(default=None, pattern=r"^review_[a-f0-9]{64}$")
    expected_acceptance_fingerprint: Optional[str] = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class OperationalItemCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0)
    source_order_item_id: str = Field(min_length=1, max_length=300)
    name: str = Field(min_length=1, max_length=120)
    linked_spec_keys: list[str] = Field(default_factory=list, max_length=30)
    # Independent operational item media; never added to the source gallery.
    operational_image: Optional[OperationalImageInput] = None


class OperationalItemImageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0)
    operational_image: OperationalImageInput


class OperationalItemStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0)
    preparation_status: Optional[str] = None
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)


async def _ensure_indexes(db: Any) -> None:
    await db[WORKFLOWS].create_index([("user_id", 1), ("order_number", 1)], unique=True)
    await db[PREFERENCES].create_index(
        [("user_id", 1), ("product_key", 1), ("option_signature", 1)], unique=True
    )
    await db[EVENTS].create_index([("user_id", 1), ("order_number", 1), ("occurred_at", -1)])


def _state_map(workflow: Optional[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {
        _text(row.get("order_item_id")): dict(row)
        for row in (workflow or {}).get("items", [])
        if isinstance(row, dict) and _text(row.get("order_item_id"))
    }


async def _preference_map(db: Any, user_id: str, identities: list[Any]) -> dict[tuple[str, str], dict[str, Any]]:
    keys = [build_image_preference_identity(item)[:2] for item in identities]
    clauses = [{"product_key": product_key, "option_signature": signature} for product_key, signature in keys]
    if not clauses:
        return {}
    docs = await db[PREFERENCES].find(
        {"user_id": user_id, "$or": clauses}, {"_id": 0}
    ).to_list(len(clauses))
    return {(doc["product_key"], doc["option_signature"]): doc for doc in docs}


def _item_view(item: Any, saved: Optional[dict[str, Any]], preference: Optional[dict[str, Any]]) -> dict[str, Any]:
    saved = saved or {}
    gallery = []
    for url in [*(getattr(item, "image_urls", None) or []), getattr(item, "image_url", None)]:
        normalized = _text(url)
        if normalized and normalized not in gallery:
            gallery.append(normalized)

    if _text(saved.get("selected_image_url")):
        selected = _text(saved["selected_image_url"])
        source = saved.get("selected_image_source") or "manual"
    elif (
        preference
        and _text(preference.get("selected_image_url"))
        and _text(preference.get("selected_image_url")) in gallery
    ):
        selected = _text(preference["selected_image_url"])
        source = "learned_preference"
    else:
        selected = _text(getattr(item, "image_url", None)) or (gallery[0] if gallery else "")
        source = "source_default"

    return {
        **item.model_dump(mode="json"),
        "gallery": gallery,
        "review_status": saved.get("review_status") or "pending_review",
        "selected_image_url": selected or None,
        "selected_image_source": source,
        "preparation_note": saved.get("preparation_note") or "",
        "internal_note": saved.get("internal_note") or "",
        "item_revision": int(saved.get("revision") or 0),
    }


async def _review_item_identities(db: Any, user_id: str, order: OrderDTO, *, local_only: bool = False) -> list[Any]:
    """Build review items and refresh incomplete galleries once from Salla.

    Normal order reads remain local. The review stage is the one place where
    seeing every catalogue image is operationally required, so a product with
    a one-image cache is refreshed and the full gallery is persisted locally.
    """
    identities = await enrich_order_item_identity(
        db,
        user_id=user_id,
        items=map_order_item_identities(order),
    )
    identities = await enrich_order_item_images(
        db, user_id=user_id, items=identities
    )
    if local_only:
        return identities

    def gallery_digest(product_id, sku, images):
        content = json.dumps([product_id, sku, images], ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), default=str)
        return hashlib.sha256(content.encode("utf-8")).hexdigest()

    def single_image(images):
        if not isinstance(images, list) or len(images) != 1:
            return False
        image = images[0]
        value = image if isinstance(image, str) else (
            image.get("url") or image.get("original") or image.get("src")
            if isinstance(image, dict) else ""
        )
        return _text(value).startswith(("https://", "http://"))

    # Only the exact-SKU fallback below can prove that a fresh one-image gallery
    # is complete. Legacy partial-sync timestamps are deliberately insufficient.
    # This media-only proof expires; it never caches order/review authority.
    confirmed_single_pairs: set[tuple[str, str]] = set()
    candidates = {
        (_text(getattr(item, "product_id", None)), _text(getattr(item, "sku", None)))
        for item in identities
        if _text(getattr(item, "product_id", None)) or _text(getattr(item, "sku", None))
    }
    incomplete_candidates = {
        (_text(getattr(item, "product_id", None)), _text(getattr(item, "sku", None)))
        for item in identities
        if len({
            _text(url)
            for url in [
                getattr(item, "image_url", None),
                *(getattr(item, "image_urls", None) or []),
            ]
            if _text(url)
        }) <= 1
    }
    product_ids = [product_id for product_id, _ in candidates if product_id]
    skus = [sku for _, sku in candidates if sku]
    clauses = []
    if product_ids:
        clauses.append({"product_id": {"$in": product_ids}})
    if skus:
        clauses.append({"sku": {"$in": skus}})
    fresh_product_ids: set[str] = set()
    fresh_skus: set[str] = set()
    if clauses:
        cursor = db.salla_products.find(
            {"user_id": user_id, "$or": clauses},
            {
                "_id": 0, "product_id": 1, "sku": 1,
                "gallery_refreshed_at": 1, "images": 1,
                "review_gallery_confirmation_v1": 1,
            },
        )
        async for cached in cursor:
            if not _text(cached.get("gallery_refreshed_at")):
                continue
            # A previous partial sync may have marked a one-image gallery as
            # complete. Stage one needs the full catalogue gallery so the
            # reviewer can choose the image matching the customer's options.
            cached_images = cached.get("images") if isinstance(cached.get("images"), list) else []
            if len(cached_images) <= 1:
                proof = cached.get("review_gallery_confirmation_v1") or {}
                if isinstance(proof, dict) and proof.get("source") == "exact_sku_listing" and single_image(cached_images):
                    try:
                        checked = datetime.fromisoformat(_text(proof.get("checked_at")).replace("Z", "+00:00"))
                        current = datetime.fromisoformat(_now().replace("Z", "+00:00"))
                        age = (current - checked).total_seconds() if checked.tzinfo else -1
                    except (ValueError, TypeError, OverflowError):
                        age = -1
                    cached_id, cached_sku = _text(cached.get("product_id")), _text(cached.get("sku"))
                    if (0 <= age <= 15 * 60 and cached_id and cached_sku
                        and proof.get("digest") == gallery_digest(cached_id, cached_sku, cached_images)):
                        confirmed_single_pairs.add((cached_id, cached_sku))
                continue
            fresh_product_ids.add(_text(cached.get("product_id")))
            fresh_skus.add(_text(cached.get("sku")))

    targets = {
        (product_id, sku)
        for product_id, sku in candidates
        if (product_id, sku) not in confirmed_single_pairs and ((product_id, sku) in incomplete_candidates or not (
            (product_id and product_id in fresh_product_ids)
            or (sku and sku in fresh_skus)
        ))
    }
    refreshed = False
    for product_id, sku in sorted(targets):
        product = None
        from_exact_sku_listing = False
        try:
            if product_id:
                response = await call_salla(db, user_id, "GET", f"/products/{product_id}")
                product = response.get("data") if isinstance(response, dict) else None
            # Some Salla product-detail responses can be partial. Search by
            # exact SKU as a fallback because the listing response includes
            # the complete `images` array used in the merchant catalogue.
            detail_images = product.get("images") if isinstance(product, dict) and isinstance(product.get("images"), list) else []
            if sku and len(detail_images) <= 1:
                response = await call_salla(
                    db, user_id, "GET", "/products",
                    params={"keyword": sku, "per_page": 10},
                )
                rows = response.get("data") if isinstance(response, dict) else []
                product = next(
                    (
                        row for row in rows
                        if isinstance(row, dict) and _normalized(row.get("sku")) == _normalized(sku)
                    ),
                    None,
                )
                from_exact_sku_listing = isinstance(product, dict)
        except SallaError:
            # If fetching by id failed, still try the SKU listing endpoint.
            if not sku:
                continue
            try:
                response = await call_salla(
                    db, user_id, "GET", "/products",
                    params={"keyword": sku, "per_page": 10},
                )
                rows = response.get("data") if isinstance(response, dict) else []
                product = next(
                    (
                        row for row in rows
                        if isinstance(row, dict) and _normalized(row.get("sku")) == _normalized(sku)
                    ),
                    None,
                )
                from_exact_sku_listing = isinstance(product, dict)
            except SallaError:
                continue

        if not isinstance(product, dict):
            continue
        images = product.get("images") if isinstance(product.get("images"), list) else []
        cached_product_id = _text(product.get("id")) or product_id
        if not cached_product_id or not (
            images or product.get("main_image") or product.get("thumbnail")
        ):
            continue
        cached_sku = _text(product.get("sku")) or sku
        proof = None
        if (from_exact_sku_listing and (not product_id or product_id == cached_product_id)
            and cached_sku == sku and single_image(product.get("images"))):
            proof = {"source": "exact_sku_listing", "checked_at": _now(),
                     "digest": gallery_digest(cached_product_id, cached_sku, images)}
        await db.salla_products.update_one(
            {"user_id": user_id, "product_id": cached_product_id},
            {"$set": {
                "user_id": user_id,
                "product_id": cached_product_id,
                "name": _text(product.get("name")),
                "sku": cached_sku,
                "main_image": product.get("main_image") or "",
                "thumbnail": product.get("thumbnail") or "",
                "images": images,
                "gallery_refreshed_at": _now(),
                "review_gallery_confirmation_v1": proof,
            }, "$setOnInsert": {"created_at": _now()}},
            upsert=True,
        )
        refreshed = True

    if refreshed:
        identities = await enrich_order_item_identity(
            db,
            user_id=user_id,
            items=identities,
        )
        identities = await enrich_order_item_images(db, user_id=user_id, items=identities)
    return identities


async def _salla_admin_url(db: Any, user_id: str, order_number: str) -> str:
    row = await db["unified_orders"].find_one(
        {"user_id": user_id, "order_number": order_number},
        {"_id": 0, "raw_by_source.salla_direct.urls.admin": 1, "raw_by_source.salla_direct.urls.customer": 1},
    ) or {}
    raw = ((row.get("raw_by_source") or {}).get("salla_direct") or {})
    urls = raw.get("urls") if isinstance(raw.get("urls"), dict) else {}
    return _text(urls.get("admin"))


async def _detail(db: Any, user_id: str, order: OrderDTO, *, local_only: bool = False, session_context=None) -> dict[str, Any]:
    from accounting_write_control import AccountingDatabase
    from pymongo.read_concern import ReadConcern
    from order_review_approval import ReadSnapshot
    # Preserve existing explicit gallery refresh outside the read transaction.
    if not local_only:
        await _review_item_identities(db, user_id, order, local_only=False)
    from order_review_product_defaults import apply_product_defaults
    await apply_product_defaults(db, user_id=user_id, order=order,
                                 identities=map_order_item_identities(order))
    raw_db = db.current() if isinstance(db, AccountingDatabase) else db
    async with await raw_db.client.start_session() as session:
        async with session.start_transaction(read_concern=ReadConcern("snapshot")):
            scoped = ReadSnapshot(raw_db, session)
            current = await get_order(MongoOrderRepository(scoped), user_id=user_id,
                                      order_number=order.order_number)
            return await _display_detail(scoped, user_id, current, session_context=session_context)


async def _display_detail(db: Any, user_id: str, order: OrderDTO, *, session_context=None) -> dict[str, Any]:
    from review_gift_address import gift_address_review
    from order_review_acceptance_snapshot import acceptance_snapshot
    from order_review_approval import approval_fingerprint, issue_token
    approval_order = order
    enriched_orders = await enrich_order_recipients(
        db,
        user_id=user_id,
        orders=[order],
    )
    order = enriched_orders[0] if enriched_orders else order
    identities = await _review_item_identities(db, user_id, order, local_only=True)
    workflow = await db[WORKFLOWS].find_one(
        {"user_id": user_id, "order_number": order.order_number}, {"_id": 0}
    )
    from order_review_product_defaults import assert_pending_auto_cards_current
    assert_pending_auto_cards_current(workflow, identities)
    states = _state_map(workflow)
    preferences = await _preference_map(db, user_id, identities)
    item_views = []
    for item in identities:
        product_key, signature, _ = build_image_preference_identity(item)
        item_views.append(_item_view(item, states.get(item.order_item_id), preferences.get((product_key, signature))))
    source = await db.unified_orders.find_one({"user_id": user_id, "order_number": order.order_number}) or {}
    acceptance = await acceptance_snapshot(db, user_id=user_id, order=approval_order)
    digest = approval_fingerprint(source, approval_order, acceptance, workflow, identities, user_id=user_id)
    revision = int((workflow or {}).get("revision") or 0)
    context = None
    if session_context is not None:
        from review_completion_readback import approval_context
        context = approval_context(user_id=user_id, actor_id=session_context["actor_id"],
            order_number=order.order_number, revision=revision, session=session_context)
    return {
        "approval_fingerprint": digest,
        "gift_address_review": gift_address_review(source),
        **({"approval_context": {**context, "approval_fingerprint": digest}} if context else {}),
        "approval_token": issue_token(digest, user_id=user_id, order_number=order.order_number, revision=revision, context=context),
        "order": {**order.model_dump(mode="json"), "salla_admin_url": await _salla_admin_url(db, user_id, order.order_number)},
        "stage": (workflow or {}).get("stage") or "pending_review",
        "revision": int((workflow or {}).get("revision") or 0),
        "items": item_views,
        "operational_items": list((workflow or {}).get("operational_items") or []),
        "customer_service_instructions": [instruction_banner(row) for row in (workflow or {}).get("customer_service_instructions") or []],
    }


async def _sync_salla_reviewed(db: Any, user_id: str, order: OrderDTO) -> tuple[str, Optional[str]]:
    from order_review_completion import PROVIDER_DISPATCH
    journal = PROVIDER_DISPATCH.get()
    internal_id = _text(order.source.source_order_id) or _text(order.order_id)
    if not internal_id:
        return "pending", "missing_salla_order_id"
    async def guarded_call(method, path, **kwargs):
        from order_review_completion import guard_provider_request, PROVIDER_CALL_TIMEOUT_SECONDS
        await guard_provider_request(method)
        return await asyncio.wait_for(
            call_salla(db, user_id, method, path, **kwargs),
            timeout=PROVIDER_CALL_TIMEOUT_SECONDS,
        )

    async def observed():
        response = await guarded_call("GET", f"/orders/{internal_id}")
        data = response.get("data") if isinstance(response, dict) else None
        if not isinstance(data, dict) or _text(data.get("id")) != internal_id:
            raise ValueError("unverified_salla_order_identity")
        value = data.get("status")
        if not isinstance(value, dict):
            raise ValueError("unverified_salla_order_status")
        from product_fulfillment_rules import order_is_active, payment_is_eligible
        customized = value.get("customized")
        name = customized.get("name") if isinstance(customized, dict) else customized
        check = order.model_copy(update={"status": value.get("slug"), "status_native": name or value.get("name")})
        if not order_is_active(check):
            raise ValueError("salla_order_not_active")
        # Do not approve a stale local order while its webhook is still in
        # flight. Read the authoritative lines without ingesting/materializing.
        items = []
        page = 1
        while True:
            item_response = await guarded_call("GET", "/orders/items",
                                            params={"order_id": internal_id, "page": page})
            rows = item_response.get("data") if isinstance(item_response, dict) else None
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise ValueError("unverified_salla_items")
            items.extend(rows)
            pagination = item_response.get("pagination") or {}
            pages = int(pagination.get("totalPages") or pagination.get("total_pages") or pagination.get("last_page") or 1)
            if page >= pages:
                break
            page += 1
            if page > 100:
                raise ValueError("salla_items_truncated")
        from order_engine.mapper import map_salla_order
        from order_review_completion import provider_fingerprint
        provider_order = map_salla_order({**data, "items": items})
        if (provider_order.order_number != order.order_number
                or not payment_is_eligible(provider_order.payment)
                or provider_fingerprint(provider_order) != provider_fingerprint(order)):
            raise ValueError("salla_review_source_changed")
        return _text(name) in REVIEWED_STATUS_NAMES or _text(value.get("name")) in REVIEWED_STATUS_NAMES

    try:
        # Retry/readback never posts a duplicate status transition when the
        # previous attempt succeeded but its response or local commit was lost.
        if await observed():
            return "sent", None
        if journal and journal["read_only"]:
            return "confirmation_pending", "salla_review_status_unconfirmed"
        statuses = await guarded_call("GET", "/orders/statuses")
        status_id = _reviewed_status_id(statuses)
        if status_id is None:
            return "pending", "reviewed_status_not_found"
        try:
            await guarded_call("POST", f"/orders/{internal_id}/status", json={"status_id": status_id})
        except (SallaError, httpx.RequestError, ValueError, TimeoutError) as exc:
            if journal:
                # Only the client's explicit HTTP rejection format proves this
                # endpoint rejected. Auth errors and 5xx/timeouts are ambiguous.
                rejected = (isinstance(exc, SallaError) and exc.status_code in (400, 403, 404, 409, 422, 429)
                            and str(exc).startswith(f"Salla POST /orders/{internal_id}/status → {exc.status_code}:"))
                await journal["record"]("rejected" if rejected else "outcome_unknown", {
                    "error_type": type(exc).__name__, "reported_status": getattr(exc, "status_code", None),
                    "phase": "status_post",
                })
                if rejected:
                    return "pending", f"salla_{exc.status_code}"
            # The provider may have committed before a timeout/invalid response.
            # Only authoritative readback can classify this as success.
            if await observed():
                return "sent", None
            return "confirmation_pending" if journal else "pending", "salla_review_status_unconfirmed"
        if journal:
            # call_salla returns decoded JSON, not HTTP metadata. Do not invent
            # an HTTP status or equate response receipt with confirmed review.
            await journal["record"]("response_received", {"phase": "status_post"})
        return ("sent", None) if await observed() else (
            "confirmation_pending" if journal else "pending", "salla_review_status_unconfirmed")
    except (SallaError, httpx.RequestError, ValueError, TimeoutError) as exc:
        if journal:
            if isinstance(exc, ValueError):
                if journal["possible"] and isinstance(exc, json.JSONDecodeError):
                    return "confirmation_pending", "invalid_provider_json"
                # Provider identity/payment/line/cancellation guards remain hard
                # failures, never eventual-consistency successes or waits.
                allowed = {"unverified_salla_order_identity", "unverified_salla_order_status",
                           "salla_order_not_active", "unverified_salla_items", "salla_items_truncated",
                           "salla_review_source_changed"}
                reason = str(exc) if str(exc) in allowed else "invalid_provider_response"
                raise HTTPException(409, detail={"code": "review_provider_validation_failed", "reason": reason}) from None
            if journal["possible"]:
                return "confirmation_pending", f"salla_{exc.status_code}" if isinstance(exc, SallaError) else type(exc).__name__
        return "pending", f"salla_{exc.status_code}" if isinstance(exc, SallaError) else type(exc).__name__


def make_order_review_router(db: Any, current_user: Callable) -> APIRouter:
    router = APIRouter(prefix="/order-reviews-v1", tags=["order-review-stage-one"])
    repository = MongoOrderRepository(db)
    from source_added_item_review import register_source_addition_routes
    register_source_addition_routes(router, db, current_user)

    @router.get("")
    async def list_pending_reviews(
        limit: int = Query(15, ge=1, le=50),
        cursor: Optional[str] = Query(default=None),
        search: Optional[str] = Query(default=None, max_length=50),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        reviewer = _require_reviewer(user)
        merchant_id = _merchant_user_id(reviewer)
        exact_order_number = _text(search).lstrip("#").strip()
        if exact_order_number:
            order = await _find_pending_review_order(
                db,
                repository,
                user_id=merchant_id,
                order_number=exact_order_number,
                local_only=True,
            )
            return {
                "items": [order.model_dump(mode="json")] if order else [],
                "total_count": int(order is not None),
                "next_cursor": None,
                "skipped_invalid": 0,
            }
        from order_engine.service import _decode_cursor, _encode_cursor
        try:
            position = _decode_cursor(cursor) if cursor else {}
        except InvalidOrderCursorError as exc:
            raise HTTPException(400, detail={"code": "invalid_orders_cursor"}) from exc
        rows, total = await repository.cursor_pending_review_order_numbers(
            user_id=merchant_id, limit=limit + 1, workflow_collection=WORKFLOWS,
            completed_stages=REVIEW_COMPLETED_STAGES,
            before_order_date=position.get("order_date"),
            before_order_number=position.get("order_number"),
        )
        visible = rows[:limit]
        numbers = [row["order_number"] for row in visible]
        orders = await get_orders(repository, user_id=merchant_id, order_numbers=numbers)
        page_items = await enrich_order_recipients(
            db, user_id=merchant_id, orders=[orders[n] for n in numbers if n in orders],
        )
        next_cursor = (_encode_cursor(visible[-1]["order_date"], visible[-1]["order_number"])
                       if len(rows) > limit and visible else None)
        return {"items": [order.model_dump(mode="json") for order in page_items],
                "next_cursor": next_cursor, "total_count": total,
                "skipped_invalid": len(numbers) - len(page_items)}

    @router.get("/pages")
    async def list_pending_review_pages(
        page: int = Query(1, ge=1, le=100_000),
        limit: int = Query(10, ge=1, le=50),
        search: Optional[str] = Query(default=None, max_length=100),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        reviewer = _require_reviewer(user)
        merchant_id = _merchant_user_id(reviewer)
        search_text = _text(search)
        numbers, total_count = await repository.numbered_pending_review_order_numbers(
            user_id=merchant_id,
            page=page,
            limit=limit,
            workflow_collection=WORKFLOWS,
            completed_stages=REVIEW_COMPLETED_STAGES,
            search=search_text,
        )
        orders = await get_orders(repository, user_id=merchant_id, order_numbers=numbers)
        ordered_rows = [orders[number] for number in numbers if number in orders]
        ordered_rows = await enrich_order_recipients(
            db,
            user_id=merchant_id,
            orders=ordered_rows,
        )
        return {
            "items": [order.model_dump(mode="json") for order in ordered_rows],
            "page": page,
            "total_count": total_count,
            "search_applied": search_text,
        }

    @router.get("/reviewed")
    async def list_reviewed_reviews(
        limit: int = Query(50, ge=1, le=100),
        page: int = Query(1, ge=1, le=100_000),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        reviewer = _require_reviewer(user)
        merchant_id = _merchant_user_id(reviewer)
        # Page and count one tenant's Mezan workflow membership together. Salla
        # status may legitimately stay pending after a completed local review.
        result = await db[WORKFLOWS].aggregate([
            {"$match": {"user_id": merchant_id, "stage": "reviewed"}},
            {"$facet": {
                "items": [
                    {"$sort": {"reviewed_at": -1, "order_number": -1}},
                    {"$skip": (page - 1) * limit},
                    {"$limit": limit},
                    {"$project": {"_id": 0}},
                ],
                "count": [{"$count": "value"}],
            }},
        ]).to_list(length=1)
        result = result[0] if result else {}
        workflows = result.get("items", [])
        counts = result.get("count", [])
        total_count = int(counts[0]["value"]) if counts else 0
        items = []
        for workflow in workflows:
            order_number = _text(workflow.get("order_number"))
            if not order_number:
                continue
            try:
                order = await get_order(repository, user_id=merchant_id, order_number=order_number)
            except OrderNotFoundError:
                continue
            enriched_orders = await enrich_order_recipients(
                db,
                user_id=merchant_id,
                orders=[order],
            )
            order = enriched_orders[0] if enriched_orders else order
            payload = order.model_dump(mode="json")
            payload.update({
                "stage": "reviewed",
                "revision": int(workflow.get("revision") or 0),
                "reviewed_at": workflow.get("reviewed_at"),
                "items": list(workflow.get("items") or []),
                "operational_items": list(workflow.get("operational_items") or []),
                "salla_admin_url": await _salla_admin_url(db, merchant_id, order_number),
            })
            items.append(payload)
        return {"items": items, "page": page, "total_count": total_count,
                "skipped_invalid": len(workflows) - len(items),
                "next_page": page + 1 if page * limit < total_count else None}

    @router.get("/{order_number}")
    async def get_review_detail(order_number: str, local_only: bool = Query(False),
                                readback_contract_version: int = Query(1, ge=1, le=2),
                                user: dict = Depends(current_user)) -> dict[str, Any]:
        reviewer = _require_reviewer(user)
        merchant_id = _merchant_user_id(reviewer)
        if reviewer.get("_web_workspace_read"):
            local_only = True
        session_context = None
        if readback_contract_version == 2:
            from review_session_fence import review_session_context
            session_context = {**await review_session_context(db, user_id=merchant_id, actor=reviewer),
                               "actor_id": str(reviewer["id"])}

        # One central V2 refresh boundary. It reads delivery facts from Salla
        # Order Details and line items from List Order Items, never Shipments or
        # Qoyod. Failure is non-blocking so the durable local snapshot remains
        # available to the reviewer.
        if not local_only:
            await refresh_order_from_salla(
                db,
                merchant_id,
                order_number,
                force=False,
                minimum_fresh_seconds=120,
            )

        try:
            order = await get_order(repository, user_id=merchant_id, order_number=order_number)
        except OrderNotFoundError as exc:
            raise HTTPException(status_code=404, detail={"code": "order_not_found"}) from exc
        return await _detail(db, merchant_id, order, local_only=local_only, session_context=session_context)

    @router.get("/{order_number}/preparation-status")
    async def preparation_status(order_number: str, user: dict = Depends(current_user)):
        reviewer = _require_reviewer(user)
        owner = _merchant_user_id(reviewer)
        try:
            await get_order(repository, user_id=owner, order_number=order_number)
        except OrderNotFoundError as exc:
            raise HTTPException(404, detail={"code": "order_not_found"}) from exc
        from review_direct_preparation_sync import reconcile_direct_preparation_after_review
        return await reconcile_direct_preparation_after_review(db, user_id=owner, order_number=order_number,
            actor=reviewer, allow_dispatch=False, result={"ok": True, "order_number": order_number,
                "provider_read_only": True, "preparation_status_sync": {"state": "not_requested", "retry_post": False}})

    @router.post("/{order_number}/refresh-from-salla")
    async def refresh_review_source(
        order_number: str, payload: ReviewSourceRefreshRequest,
        user: dict = Depends(current_user),
    ):
        """Refresh source facts without approving or routing the review.

        Provider reads stay outside the owner transaction. Recheck the displayed
        revision and any completion operation inside the canonical source fence,
        then invalidate old approval consent in that same transaction.
        """
        from fastapi.responses import JSONResponse
        from pymongo.errors import PyMongoError

        reviewer = _require_reviewer(user)
        merchant_id = _merchant_user_id(reviewer)
        number = _text(order_number)
        selector = {"user_id": merchant_id, "order_number": number}

        async def validate(scoped):
            try:
                current = await get_order(MongoOrderRepository(scoped), user_id=merchant_id, order_number=number)
            except OrderNotFoundError:
                raise HTTPException(404, detail={"code": "order_not_found", "message": "لم يتم العثور على الطلب."}) from None
            workflow = await scoped[WORKFLOWS].find_one(selector) or {}
            # status_native includes the authoritative canonical/custom state;
            # a stale raw under_review parent must not revive a shipped order.
            pending = _normalized(current.status_native or current.status) in PENDING_REVIEW_STATUS_KEYS
            if not pending or _text(workflow.get("stage")) not in {"", "pending_review"}:
                raise HTTPException(409, detail={"code": "review_refresh_not_pending", "message": "الطلب لم يعد في انتظار المراجعة. حدّث القائمة."})
            if int(workflow.get("revision") or 0) != payload.expected_revision:
                raise HTTPException(409, detail={"code": "review_revision_conflict", "message": "تغيّرت مراجعة الطلب. حدّث بياناته قبل المحاولة."})
            from review_completion_readback import unresolved_operation
            operation = await unresolved_operation(scoped, selector)
            if operation:
                raise HTTPException(409, detail={"code": "review_refresh_completion_conflict", "message": "توجد محاولة اعتماد لهذا الطلب. تحقّق من نتيجتها قبل تحديث بياناته."})

        async def invalidate_approval(scoped):
            # Update only consent metadata: notes, choices, item identities,
            # quantities and review stage remain untouched.
            await scoped[WORKFLOWS].update_one(selector, {
                "$inc": {"revision": 1},
                "$set": {"updated_at": _now()},
                "$setOnInsert": {**selector, "stage": "pending_review", "items": []},
            }, upsert=True)

        try:
            await validate(db)
            await _ensure_indexes(db)
            result = await refresh_order_from_salla(
                db, merchant_id, number, force=True, allow_auto_fulfillment=False,
                allow_delivery_observation=False, allow_billing_eligibility=False, before_persist=validate,
                after_persist=invalidate_approval,
            )
            if not (result.get("ok") is True and result.get("found") is True
                    and result.get("updated") is True and not result.get("skipped")
                    and not result.get("created") and result.get("order_number") == number
                    and result.get("refreshed_at")):
                if result.get("needs_reauth"):
                    code, http_status, message = "salla_reauth_required", 409, "يحتاج ربط سلة إلى إعادة اعتماد من مدير المتجر."
                elif result.get("code") == "order_not_found_in_salla":
                    code, http_status, message = "order_not_found_in_salla", 404, "لم يتم العثور على الطلب في سلة."
                elif result.get("skipped") or result.get("blocked"):
                    code, http_status, message = "review_refresh_not_applied", 409, "لم تُطبّق بيانات جديدة من سلة. حدّث بيانات الطلب ثم أعد التحقق."
                else:
                    code, http_status, message = "review_refresh_failed", 502, "تعذّر تحديث بيانات الطلب من سلة. بيانات المراجعة محفوظة؛ أعد المحاولة لاحقًا."
                raise HTTPException(http_status, detail={"code": code, "message": message})
            return JSONResponse({
                "ok": True, "found": True, "updated": True, "order_number": number,
                "revision": payload.expected_revision + 1, "refreshed_at": result["refreshed_at"],
                "items_count": result.get("items_count", 0), "source": "salla",
                "approval_requires_reload": True,
            }, headers={"Cache-Control": "no-store"})
        except PyMongoError:
            raise HTTPException(503, headers={"Cache-Control": "no-store"}, detail={
                "code": "review_refresh_outcome_unknown", "message": "تعذّر تأكيد نتيجة التحديث. حدّث بيانات الطلب قبل إعادة المحاولة.",
            }) from None
        except HTTPException as exc:
            exc.headers = {**(exc.headers or {}), "Cache-Control": "no-store"}
            raise

    @router.post("/{order_number}/operational-items")
    async def create_operational_item(
        order_number: str,
        payload: OperationalItemCreateRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        reviewer = _require_reviewer(user)
        user_id = _merchant_user_id(reviewer)
        actor_id = str(reviewer["id"])
        await _ensure_indexes(db)
        await enforce_stage_instructions(
            db,
            user_id=user_id,
            order_number=order_number,
            order_item_id=payload.source_order_item_id,
            stage="pending_review",
            actor_id=actor_id,
        )
        try:
            order = await get_order(repository, user_id=user_id, order_number=order_number)
        except OrderNotFoundError as exc:
            raise HTTPException(status_code=404, detail={"code": "order_not_found"}) from exc
        identities = await _review_item_identities(db, user_id, order, local_only=True)
        source_item = next(
            (item for item in identities if item.order_item_id == payload.source_order_item_id),
            None,
        )
        if source_item is None:
            raise HTTPException(status_code=404, detail={"code": "order_item_not_found"})

        workflow = await db[WORKFLOWS].find_one(
            {"user_id": user_id, "order_number": order.order_number}, {"_id": 0}
        )
        if (workflow or {}).get("stage") in REVIEW_COMPLETED_STAGES:
            raise HTTPException(status_code=409, detail={"code": "review_already_completed"})
        revision = int((workflow or {}).get("revision") or 0)
        if revision != payload.expected_revision:
            raise HTTPException(status_code=409, detail={"code": "review_revision_conflict"})

        selected_keys = {_normalized(value) for value in payload.linked_spec_keys if _text(value)}
        linked_specs = []
        seen_specs = set()
        for option in getattr(source_item, "options", None) or []:
            name = _text(getattr(option, "name", None))
            value = _text(getattr(option, "value", None))
            key = _normalized(name)
            if key in selected_keys and key not in seen_specs and value:
                linked_specs.append({"name": name, "value": value, "key": key})
                seen_specs.add(key)
        for name in ("color", "size", "material"):
            value = _text(getattr(source_item, name, None))
            key = _normalized(name)
            if key in selected_keys and key not in seen_specs and value:
                linked_specs.append({"name": name, "value": value, "key": key})
                seen_specs.add(key)
        for field in getattr(source_item, "custom_fields", None) or []:
            if not isinstance(field, dict):
                continue
            name = _text(field.get("name") or field.get("label") or field.get("title") or field.get("question") or field.get("key"))
            key = _normalized(name)
            if key not in selected_keys or key in seen_specs:
                continue
            raw_value = field.get("value") or field.get("answer") or field.get("selected") or field.get("choice") or field.get("text") or field.get("response")
            value = _text(raw_value.get("name") if isinstance(raw_value, dict) else raw_value)
            if value:
                linked_specs.append({"name": name, "value": value, "key": key})
                seen_specs.add(key)

        now = _now()
        operational_items = list((workflow or {}).get("operational_items") or [])
        operational_item_id = f"op:{uuid.uuid4().hex}"
        uploaded_image = None
        if payload.operational_image is not None:
            uploaded_image = await upload_operational_image(
                db, user_id=user_id, actor_id=actor_id, source_item=source_item,
                operational_name=payload.name, linked_specs=linked_specs,
                payload=payload.operational_image, order_number=order.order_number,
                operational_item_id=operational_item_id,
            )
            selected_operational_image = uploaded_image["url"]
            image_source = "operational_upload"
        else:
            selected_operational_image = await learned_operational_image(
                db, user_id=user_id, source_item=source_item,
                operational_name=payload.name, linked_specs=linked_specs,
            )
            image_source = "operational_learned" if selected_operational_image else None
        operational_item = {
            "operational_item_id": operational_item_id,
            "image_url": selected_operational_image,
            "image_source": image_source,
            "item_type": "internal_operational",
            "name": _text(payload.name),
            "quantity": 1,
            "source_order_item_id": source_item.order_item_id,
            "source_product_name": _text(getattr(source_item, "name", None)),
            "linked_specs": linked_specs,
            "preparation_status": "pending",
            "blocks_order_completion": True,
            "supplier_export": False,
            "salla_product": False,
            "financial_item": False,
            "created_at": now,
            "created_by": actor_id,
        }
        operational_items.append(operational_item)
        from order_review_product_defaults import template_for, operational_action, append_action
        template = template_for(source_item, operational_item)
        if template:
            operational_item.update(default_template_id=template["id"], default_product_key=template["product_key"])
        default_action = await operational_action(db, user_id=user_id, actor_id=actor_id,
            item=source_item, card=operational_item, allow_create=True)

        # Mark linked option/custom-field keys on the source product as moved to
        # an internal operational item. Supplier/preparation exports must omit
        # these keys from the source product because their content is now owned
        # by the operational card (for example, gift-card text).
        states = _state_map(workflow)
        source_state = states.get(
            source_item.order_item_id,
            {"order_item_id": source_item.order_item_id, "review_status": "pending_review", "revision": 0},
        )
        existing_excluded = {
            _normalized(value)
            for value in source_state.get("supplier_export_excluded_spec_keys") or []
            if _text(value)
        }
        existing_excluded.update(seen_specs)
        source_state["supplier_export_excluded_spec_keys"] = sorted(existing_excluded)
        source_state["moved_to_operational_item_ids"] = list(dict.fromkeys([
            *(source_state.get("moved_to_operational_item_ids") or []),
            operational_item["operational_item_id"],
        ]))
        source_state["revision"] = int(source_state.get("revision") or 0) + 1
        source_state["updated_at"] = now
        source_state["updated_by"] = actor_id
        states[source_item.order_item_id] = source_state

        new_doc = {
            **(workflow or {}),
            "user_id": user_id,
            "order_number": order.order_number,
            "order_id": order.order_id,
            "stage": "pending_review",
            "revision": revision + 1,
            "items": list(states.values()),
            "operational_items": operational_items,
            "default_actions": append_action(workflow, default_action),
            "updated_at": now,
            "updated_by": actor_id,
        }
        new_doc.pop("_id", None)
        try:
            if workflow:
                result = await db[WORKFLOWS].replace_one(
                    {"user_id": user_id, "order_number": order.order_number, "revision": revision},
                    new_doc,
                )
                if not result.matched_count:
                    raise HTTPException(status_code=409, detail={"code": "review_revision_conflict"})
            else:
                new_doc["created_at"] = now
                try:
                    await db[WORKFLOWS].insert_one(new_doc)
                except DuplicateKeyError as exc:
                    raise HTTPException(status_code=409, detail={"code": "review_revision_conflict"}) from exc
        except Exception:
            if uploaded_image is not None:
                await forget_unattached_image(db, user_id=user_id, image_id=uploaded_image["id"])
            raise
        if uploaded_image is not None:
            await remember_operational_image(db, user_id=user_id, actor_id=actor_id, image=uploaded_image)
        await db[EVENTS].insert_one({
            "user_id": user_id,
            "order_number": order.order_number,
            "operational_item_id": operational_item["operational_item_id"],
            "event_type": "operational_item_created",
            "occurred_at": now,
            "actor_id": actor_id,
        })
        return await _detail(db, user_id, order, local_only=True)


    @router.post("/{order_number}/operational-items/{operational_item_id:path}/image")
    async def update_operational_item_image(
        order_number: str, operational_item_id: str,
        payload: OperationalItemImageRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        """Add/replace only the selected operational card image in pending review.

        Do not change source product media or already-reviewed snapshots.
        A failed optimistic CAS removes the newly uploaded, unreferenced blob.
        """
        reviewer = _require_reviewer(user)
        user_id = _merchant_user_id(reviewer)
        actor_id = _text(reviewer.get("id"))
        try:
            order = await get_order(repository, user_id=user_id, order_number=order_number)
        except OrderNotFoundError as exc:
            raise HTTPException(404, detail={"code": "order_not_found"}) from exc
        workflow = await db[WORKFLOWS].find_one(
            {"user_id": user_id, "order_number": order.order_number}, {"_id": 0},
        )
        if not workflow:
            raise HTTPException(404, detail={"code": "review_workflow_not_found"})
        if workflow.get("stage") in REVIEW_COMPLETED_STAGES:
            raise HTTPException(409, detail={"code": "review_already_completed"})
        revision = int(workflow.get("revision") or 0)
        if revision != payload.expected_revision:
            raise HTTPException(409, detail={"code": "review_revision_conflict"})
        operational_rows = [dict(row) for row in workflow.get("operational_items") or []]
        target = next((row for row in operational_rows if _text(row.get("operational_item_id")) == operational_item_id), None)
        if target is None:
            raise HTTPException(404, detail={"code": "operational_item_not_found"})
        await enforce_stage_instructions(
            db, user_id=user_id, order_number=order.order_number,
            order_item_id=_text(target.get("source_order_item_id")),
            stage="pending_review", actor_id=actor_id,
        )
        identities = await _review_item_identities(db, user_id, order, local_only=True)
        source_item = next(
            (item for item in identities if item.order_item_id == _text(target.get("source_order_item_id"))),
            None,
        )
        if source_item is None:
            raise HTTPException(409, detail={"code": "operational_source_item_not_found"})
        uploaded = await upload_operational_image(
            db, user_id=user_id, actor_id=actor_id, source_item=source_item,
            operational_name=_text(target.get("name")), linked_specs=list(target.get("linked_specs") or []),
            payload=payload.operational_image, order_number=order.order_number,
            operational_item_id=operational_item_id,
        )
        now = _now()
        target["image_url"] = uploaded["url"]
        target["image_source"] = "operational_upload"
        target["updated_at"] = now
        target["updated_by"] = actor_id
        from order_review_product_defaults import template_for, operational_action, append_action
        template = template_for(source_item, target)
        if template:
            target.update(default_template_id=template["id"], default_product_key=template["product_key"])
        default_action = await operational_action(db, user_id=user_id, actor_id=actor_id,
            item=source_item, card=target, allow_create=False)
        try:
            updated = await db[WORKFLOWS].update_one(
                {"user_id": user_id, "order_number": order.order_number,
                 "revision": revision, "stage": "pending_review",
                 "operational_items.operational_item_id": operational_item_id},
                {"$set": {"operational_items": operational_rows, "default_actions": append_action(workflow, default_action), "updated_at": now,
                          "updated_by": actor_id}, "$inc": {"revision": 1}},
            )
            if updated.matched_count != 1:
                raise HTTPException(409, detail={"code": "review_revision_conflict"})
        except Exception:
            await forget_unattached_image(db, user_id=user_id, image_id=uploaded["id"])
            raise
        await remember_operational_image(db, user_id=user_id, actor_id=actor_id, image=uploaded)
        await db[EVENTS].insert_one({
            "user_id": user_id, "order_number": order.order_number,
            "operational_item_id": operational_item_id, "event_type": "operational_image_updated",
            "image_id": uploaded["id"], "actor_id": actor_id, "occurred_at": now,
        })
        return await _detail(db, user_id, order, local_only=True)

    @router.patch("/{order_number}/operational-items/{operational_item_id:path}")
    async def update_operational_item_status(
        order_number: str,
        operational_item_id: str,
        payload: OperationalItemStatusRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        reviewer = _require_reviewer(user)
        user_id = _merchant_user_id(reviewer)
        actor_id = str(reviewer["id"])
        await enforce_stage_instructions(
            db,
            user_id=user_id,
            order_number=order_number,
            stage="pending_review",
            actor_id=actor_id,
            order_wide=True,
        )
        if payload.preparation_status is not None:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "operational_status_managed_in_assembly",
                    "message": "جاهزية المنتج التشغيلي تُسجل من صفحة التجميع والعنونة فقط.",
                },
            )
        if payload.preparation_status is None and payload.name is None:
            raise HTTPException(status_code=422, detail={"code": "operational_item_update_required"})
        workflow = await db[WORKFLOWS].find_one(
            {"user_id": user_id, "order_number": order_number}, {"_id": 0}
        )
        revision = int((workflow or {}).get("revision") or 0)
        if revision != payload.expected_revision:
            raise HTTPException(status_code=409, detail={"code": "review_revision_conflict"})
        operational_items = list((workflow or {}).get("operational_items") or [])
        target = next((row for row in operational_items if _text(row.get("operational_item_id")) == operational_item_id), None)
        if target is None:
            raise HTTPException(status_code=404, detail={"code": "operational_item_not_found"})
        if (workflow or {}).get("stage") in REVIEW_COMPLETED_STAGES:
            raise HTTPException(409, detail={"code": "review_already_completed"})
        order = await get_order(repository, user_id=user_id, order_number=order_number)
        source_item = next((item for item in map_order_item_identities(order)
                            if item.order_item_id == target.get("source_order_item_id")), None)
        if source_item is None:
            raise HTTPException(409, detail={"code": "operational_source_item_not_found"})
        if payload.name is not None:
            target["name"] = _text(payload.name)
        from order_review_product_defaults import template_for, operational_action, append_action
        template = template_for(source_item, target)
        if template:
            target.update(default_template_id=template["id"], default_product_key=template["product_key"])
        default_action = await operational_action(db, user_id=user_id, actor_id=actor_id,
            item=source_item, card=target, allow_create=False)
        target["updated_at"] = _now()
        target["updated_by"] = actor_id
        result = await db[WORKFLOWS].update_one(
            {"user_id": user_id, "order_number": order_number, "revision": revision},
            {"$set": {"operational_items": operational_items, "default_actions": append_action(workflow, default_action), "revision": revision + 1, "updated_at": _now(), "updated_by": actor_id}},
        )
        if not result.matched_count:
            raise HTTPException(status_code=409, detail={"code": "review_revision_conflict"})
        return await _detail(db, user_id, order, local_only=True)

    @router.delete("/{order_number}/operational-items/{operational_item_id:path}")
    async def unlink_operational_item(
        order_number: str,
        operational_item_id: str,
        expected_revision: int = Query(ge=0),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        reviewer = _require_reviewer(user)
        user_id = _merchant_user_id(reviewer)
        actor_id = str(reviewer["id"])
        await enforce_stage_instructions(
            db,
            user_id=user_id,
            order_number=order_number,
            stage="pending_review",
            actor_id=actor_id,
            order_wide=True,
        )
        workflow = await db[WORKFLOWS].find_one(
            {"user_id": user_id, "order_number": order_number}, {"_id": 0}
        )
        if not workflow:
            raise HTTPException(status_code=404, detail={"code": "review_workflow_not_found"})
        if workflow.get("stage") in REVIEW_COMPLETED_STAGES:
            raise HTTPException(status_code=409, detail={"code": "review_already_completed"})
        revision = int(workflow.get("revision") or 0)
        if revision != expected_revision:
            raise HTTPException(status_code=409, detail={"code": "review_revision_conflict"})

        operational_items = list(workflow.get("operational_items") or [])
        target = next((row for row in operational_items if _text(row.get("operational_item_id")) == operational_item_id), None)
        if target is None:
            raise HTTPException(status_code=404, detail={"code": "operational_item_not_found"})
        remaining = [row for row in operational_items if _text(row.get("operational_item_id")) != operational_item_id]
        from order_review_product_defaults import forget_action, append_action
        default_action = await forget_action(db, user_id=user_id, actor_id=actor_id, card=target)

        states = _state_map(workflow)
        source_item_id = _text(target.get("source_order_item_id"))
        source_state = states.get(source_item_id)
        if source_state:
            remaining_ids = [
                value for value in (source_state.get("moved_to_operational_item_ids") or [])
                if _text(value) != operational_item_id
            ]
            source_state["moved_to_operational_item_ids"] = remaining_ids
            still_excluded = {
                _normalized(spec.get("key"))
                for row in remaining
                if _text(row.get("source_order_item_id")) == source_item_id
                for spec in (row.get("linked_specs") or [])
                if isinstance(spec, dict) and _text(spec.get("key"))
            }
            source_state["supplier_export_excluded_spec_keys"] = sorted(still_excluded | set(source_state.get("manual_supplier_export_excluded_spec_keys") or []))
            source_state["revision"] = int(source_state.get("revision") or 0) + 1
            source_state["updated_at"] = _now()
            source_state["updated_by"] = actor_id
            states[source_item_id] = source_state

        result = await db[WORKFLOWS].update_one(
            {"user_id": user_id, "order_number": order_number, "revision": revision},
            {"$set": {
                "operational_items": remaining,
                "default_actions": append_action(workflow, default_action),
                "items": list(states.values()),
                "revision": revision + 1,
                "updated_at": _now(),
                "updated_by": actor_id,
            }},
        )
        if not result.matched_count:
            raise HTTPException(status_code=409, detail={"code": "review_revision_conflict"})
        await db[EVENTS].insert_one({
            "user_id": user_id,
            "order_number": order_number,
            "operational_item_id": operational_item_id,
            "event_type": "operational_item_unlinked",
            "returned_spec_keys": sorted(_normalized(spec.get("key")) for spec in target.get("linked_specs") or [] if isinstance(spec, dict)),
            "occurred_at": _now(),
            "actor_id": actor_id,
        })
        order = await get_order(repository, user_id=user_id, order_number=order_number)
        return await _detail(db, user_id, order, local_only=True)

    @router.patch("/{order_number}/items/{order_item_id:path}")
    async def update_review_item(
        order_number: str,
        order_item_id: str,
        payload: ReviewItemPatch,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        reviewer = _require_reviewer(user)
        user_id = _merchant_user_id(reviewer)
        actor_id = str(reviewer["id"])
        await _ensure_indexes(db)
        await enforce_stage_instructions(
            db,
            user_id=user_id,
            order_number=order_number,
            order_item_id=order_item_id,
            stage="pending_review",
            actor_id=actor_id,
        )
        try:
            order = await get_order(repository, user_id=user_id, order_number=order_number)
        except OrderNotFoundError as exc:
            raise HTTPException(status_code=404, detail={"code": "order_not_found"}) from exc
        identities = await _review_item_identities(db, user_id, order)
        target = next((item for item in identities if item.order_item_id == order_item_id), None)
        if target is None:
            raise HTTPException(status_code=404, detail={"code": "order_item_not_found"})

        workflow = await db[WORKFLOWS].find_one(
            {"user_id": user_id, "order_number": order.order_number}, {"_id": 0}
        )
        if (workflow or {}).get("stage") in REVIEW_COMPLETED_STAGES:
            raise HTTPException(status_code=409, detail={"code": "review_already_completed", "message": "تمت مراجعة الطلب ولا يمكن تعديل نسخته المعتمدة من هذه المرحلة."})
        revision = int((workflow or {}).get("revision") or 0)
        if revision != payload.expected_revision:
            raise HTTPException(status_code=409, detail={"code": "review_revision_conflict", "message": "عدّل موظف آخر الطلب؛ حدّث البيانات ثم أعد المحاولة."})

        states = _state_map(workflow)
        current = states.get(order_item_id, {"order_item_id": order_item_id, "review_status": "pending_review", "revision": 0})
        changed = payload.model_fields_set - {"expected_revision"}
        if "selected_image_url" in changed:
            selected = _text(payload.selected_image_url)
            allowed = {_text(url) for url in [*(target.image_urls or []), target.image_url] if _text(url)}
            if not selected or selected not in allowed:
                raise HTTPException(status_code=422, detail={"code": "image_not_in_product_gallery", "message": "اختر صورة من صور هذا المنتج."})
            current["selected_image_url"] = selected
            current["selected_image_source"] = "manual"
        if "preparation_note" in changed:
            current["preparation_note"] = _text(payload.preparation_note)
        if "internal_note" in changed:
            current["internal_note"] = _text(payload.internal_note)
        current.update({
            "order_item_id": order_item_id,
            "review_status": "pending_review",
            "revision": int(current.get("revision") or 0) + 1,
            "updated_at": _now(),
            "updated_by": actor_id,
            "updated_by_name": _text(reviewer.get("name") or reviewer.get("email")),
        })
        states[order_item_id] = current
        new_doc = {
            **(workflow or {}),
            "user_id": user_id,
            "order_number": order.order_number,
            "order_id": order.order_id,
            "stage": "pending_review",
            "revision": revision + 1,
            "items": list(states.values()),
            "updated_at": _now(),
            "updated_by": actor_id,
        }
        new_doc.pop("_id", None)
        if workflow:
            result = await db[WORKFLOWS].replace_one(
                {"user_id": user_id, "order_number": order.order_number, "revision": revision}, new_doc
            )
            if not result.matched_count:
                raise HTTPException(status_code=409, detail={"code": "review_revision_conflict"})
        else:
            new_doc["created_at"] = new_doc["updated_at"]
            try:
                await db[WORKFLOWS].insert_one(new_doc)
            except DuplicateKeyError as exc:
                raise HTTPException(status_code=409, detail={"code": "review_revision_conflict"}) from exc

        if "selected_image_url" in changed:
            product_key, signature, option_values = build_image_preference_identity(target)
            await db[PREFERENCES].update_one(
                {"user_id": user_id, "product_key": product_key, "option_signature": signature},
                {"$set": {
                    "selected_image_url": current["selected_image_url"],
                    "option_values": option_values,
                    "source_order_number": order.order_number,
                    "source_order_item_id": order_item_id,
                    "updated_at": _now(),
                    "updated_by": actor_id,
                }, "$setOnInsert": {"created_at": _now()}},
                upsert=True,
            )
        await db[EVENTS].insert_one({
            "user_id": user_id, "order_number": order.order_number,
            "order_item_id": order_item_id, "event_type": "review_item_updated",
            "changed_fields": sorted(changed), "occurred_at": _now(), "actor_id": actor_id,
        })
        return await _detail(db, user_id, order)

    @router.post("/{order_number}/completion-operation/close")
    async def close_completion_attempt(order_number: str, payload: ReviewAttemptClosureRequest,
                                       user: dict = Depends(current_user)):
        from fastapi.responses import JSONResponse
        from pymongo.errors import PyMongoError
        from review_completion_readback import close_attempt, unknown_attempt
        from review_session_fence import review_session_context
        reviewer = _require_reviewer(user)
        merchant_id = _merchant_user_id(reviewer)
        actor_id = str(reviewer["id"])

        async def validate_order(scoped):
            try:
                order = await get_order(MongoOrderRepository(scoped), user_id=merchant_id, order_number=order_number)
            except OrderNotFoundError:
                raise HTTPException(404, detail={"code": "order_not_found", **unknown_attempt()}) from None
            if _normalized(order.status_native or order.status) not in PENDING_REVIEW_STATUS_KEYS:
                raise HTTPException(409, detail={"code": "review_not_pending", **unknown_attempt()})

        try:
            session = {**await review_session_context(db, user_id=merchant_id, actor=reviewer), "actor_id": actor_id}
            await _ensure_indexes(db)
            result = await close_attempt(db, binding=payload.model_dump(), user_id=merchant_id,
                actor_id=actor_id, order_number=order_number, session_context=session, validate_order=validate_order)
        except PyMongoError:
            raise HTTPException(503, headers={"Cache-Control": "no-store"}, detail={
                "code": "review_completion_outcome_unknown", **unknown_attempt()}) from None
        except HTTPException as exc:
            exc.headers = {**(exc.headers or {}), "Cache-Control": "no-store"}
            raise
        return JSONResponse(status_code=200 if result["state"] in {"completed", "not_committed"} else 202,
                            content=result, headers={"Cache-Control": "no-store"})

    @router.get("/{order_number}/completion-operation")
    async def completion_operation_status(order_number: str,
            readback_contract_version: int = Query(1, ge=1, le=2),
            client_request_id: Optional[str] = Query(None, max_length=36), user: dict = Depends(current_user)):
        reviewer = _require_reviewer(user)
        if readback_contract_version == 2:
            from fastapi.responses import JSONResponse
            from pymongo.errors import PyMongoError
            from review_completion_readback import read_attempt
            from review_session_fence import review_session_context
            merchant_id = _merchant_user_id(reviewer)
            try:
                await review_session_context(db, user_id=merchant_id, actor=reviewer)
                result = await read_attempt(db, user_id=merchant_id, actor_id=str(reviewer["id"]),
                    order_number=order_number, client_request_id=client_request_id)
            except PyMongoError:
                raise HTTPException(503, headers={"Cache-Control": "no-store"}, detail={"code": "review_completion_outcome_unknown",
                    "state": "unknown", "retry_post": False, "reconcile": "get_only"}) from None
            except HTTPException as exc:
                exc.headers = {**(exc.headers or {}), "Cache-Control": "no-store"}
                raise
            return JSONResponse(status_code=200 if result["state"] in {"completed", "not_committed"} else 202,
                                content=result, headers={"Cache-Control": "no-store"})
        if client_request_id is not None:
            raise HTTPException(422, detail={"code": "review_readback_version_required"})
        operation = await db.order_review_completion_operations.find_one(
            {"user_id": _merchant_user_id(reviewer), "order_number": order_number,
             "superseded_by": {"$exists": False}},
            {"_id": 1, "state": 1, "resume_attempts": 1, "resume_due_at": 1,
             "resume_block_reason": 1, "resume_last_error": 1, "completion_mode": 1}, sort=[("created_at", -1)],
        )
        return {"operation": operation}

    async def _complete_review_impl(
        order_number: str,
        payload: CompleteReviewRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        reviewer = _require_reviewer(user)
        user_id = _merchant_user_id(reviewer)
        actor_id = str(reviewer["id"])
        readback_binding = None
        session_context = None
        if payload.readback_contract_version == 2 or reviewer.get("_review_session") is not None:
            from review_session_fence import review_session_context
            session_context = {**await review_session_context(db, user_id=user_id, actor=reviewer),
                               "actor_id": actor_id}
        if payload.readback_contract_version == 2:
            from pymongo.errors import PyMongoError
            from review_completion_readback import approval_context, make_binding, require_binding, read_attempt, request_id
            if payload.reapprove_operation_id or payload.expected_acceptance_fingerprint:
                raise HTTPException(409, detail={"code": "review_reapproval_inputs_forbidden"})
            context = approval_context(user_id=user_id, actor_id=actor_id, order_number=order_number,
                                       revision=payload.expected_revision, session=session_context)
            cid = request_id(payload.client_request_id)
            try:
                previous = await db.order_review_completion_operations.find_one({
                    "user_id": user_id, "readback_binding.client_request_id": cid})
            except PyMongoError:
                raise HTTPException(503, headers={"Cache-Control": "no-store"}, detail={
                    "code": "review_completion_outcome_unknown", "state": "unknown",
                    "retry_post": False, "reconcile": "get_only"}) from None
            if previous:
                original = previous.get("readback_binding") or {}
                attempted = {**context, "client_request_id": cid,
                    "approval_token_sha256": hashlib.sha256((payload.approval_token or "").encode("utf-8")).hexdigest()}
                if any(original.get(key) != value for key, value in attempted.items()):
                    raise HTTPException(409, detail={"code": "readback_binding_conflict",
                        "retry_post": False, "reconcile": "get_only"})
            readback_binding = make_binding(client_request_id=payload.client_request_id,
                                            token=payload.approval_token, context=context)
            if previous:
                require_binding(previous, readback_binding)
                from fastapi.responses import JSONResponse
                try:
                    status = await read_attempt(db, user_id=user_id, actor_id=actor_id,
                        order_number=order_number, client_request_id=readback_binding["client_request_id"])
                except PyMongoError:
                    raise HTTPException(503, headers={"Cache-Control": "no-store"}, detail={
                        "code": "review_completion_outcome_unknown", "state": "unknown",
                        "retry_post": False, "reconcile": "get_only"}) from None
                return JSONResponse(status_code=200 if status["state"] in {"completed", "not_committed"} else 202,
                                    content=status, headers={"Cache-Control": "no-store"})
        elif payload.client_request_id is not None:
            raise HTTPException(422, detail={"code": "review_readback_version_required"})
        await _ensure_indexes(db)
        await enforce_stage_instructions(
            db,
            user_id=user_id,
            order_number=order_number,
            stage="pending_review",
            actor_id=actor_id,
            order_wide=True,
        )
        source_snapshot = await db.unified_orders.find_one(
            {"user_id": user_id, "order_number": order_number},
        ) or {}
        source_watermark = source_snapshot.get("g47_salla_snapshot") or {}
        if source_watermark.get("requires_authoritative_refresh"):
            raise HTTPException(409, detail={"code": "component_authoritative_refresh_required"})
        try:
            order = await get_order(repository, user_id=user_id, order_number=order_number)
        except OrderNotFoundError as exc:
            raise HTTPException(status_code=404, detail={"code": "order_not_found"}) from exc
        identities = await _review_item_identities(db, user_id, order, local_only=True)
        if not identities:
            raise HTTPException(status_code=409, detail={"code": "order_has_no_items", "message": "لا يمكن اعتماد طلب بلا منتجات."})
        workflow = await db[WORKFLOWS].find_one(
            {"user_id": user_id, "order_number": order.order_number}, {"_id": 0}
        )
        if (workflow or {}).get("completion_mode") not in (None, LOCAL_COMPLETION_MODE):
            raise HTTPException(409, detail={"code": "review_completion_mode_unknown"})
        if (workflow or {}).get("stage") in REVIEW_COMPLETED_STAGES:
            if readback_binding is not None:
                raise HTTPException(409, detail={"code": "review_completion_attempt_conflict",
                                                "retry_post": False, "reconcile": "get_only"})
            if workflow.get("completion_mode") == LOCAL_COMPLETION_MODE:
                operation = await db.order_review_completion_operations.find_one({
                    "_id": workflow.get("review_completion_operation_id"),
                    "user_id": user_id, "order_number": order.order_number,
                    "completion_mode": LOCAL_COMPLETION_MODE, "state": "completed",
                    "superseded_by": {"$exists": False},
                })
                if not operation or not operation.get("result"):
                    raise HTTPException(409, detail={"code": "review_completion_local_evidence_missing"})
                return {**operation["result"], "already_reviewed": True}
            return {"ok": True, "already_reviewed": True, "order_number": order.order_number}
        revision = int((workflow or {}).get("revision") or 0)
        if revision != payload.expected_revision:
            raise HTTPException(status_code=409, detail={"code": "review_revision_conflict", "message": "حدّث بيانات الطلب قبل الاعتماد."})
        states = _state_map(workflow)

        from order_review_acceptance_snapshot import acceptance_snapshot
        approved_acceptance = await acceptance_snapshot(db, user_id=user_id, order=order)

        # Product-level routing defaults are authoritative for future orders.
        # A direct warehouse route intentionally bypasses the supplier file,
        # preparation employee and preparation receipt stages.
        from order_review_export_controls import (
            ASSIGNMENT_DEFAULTS,
            DIRECT_ASSEMBLY_ROUTE,
            INTERNAL_PREPARATION_ROUTE,
            SUPPLIER_FILE_ROUTE,
            preparation_assignment_product_key,
        )
        product_keys = {
            preparation_assignment_product_key(item)
            for item in identities
        }
        default_docs = await db[ASSIGNMENT_DEFAULTS].find(
            {
                "user_id": user_id,
                "product_key": {"$in": list(product_keys)},
            },
            {"_id": 0},
        ).to_list(max(1, len(product_keys)))
        defaults_by_key = {
            _text(row.get("product_key")): row
            for row in default_docs
            if _text(row.get("product_key"))
        }
        for item in identities:
            order_item_id = _text(item.order_item_id)
            current = dict(states.get(order_item_id) or {})
            if not _text(current.get("preparation_route")):
                default = defaults_by_key.get(
                    preparation_assignment_product_key(item)
                ) or {}
                route = _text(default.get("preparation_route"))
                if route in {
                    SUPPLIER_FILE_ROUTE,
                    INTERNAL_PREPARATION_ROUTE,
                    DIRECT_ASSEMBLY_ROUTE,
                }:
                    current["preparation_route"] = route
                    current["supplier_export"] = route == SUPPLIER_FILE_ROUTE
                    current["preparation_status"] = (
                        "in_progress"
                        if route == INTERNAL_PREPARATION_ROUTE
                        else "awaiting_assembly"
                        if route == DIRECT_ASSEMBLY_ROUTE
                        else "pending_file"
                    )
                    current["assigned_employee_id"] = (
                        _text(default.get("assigned_employee_id")) or None
                        if route == INTERNAL_PREPARATION_ROUTE
                        else None
                    )
                    current["route_source"] = "product_default"
                    current["order_item_id"] = order_item_id
                    states[order_item_id] = current

        preferences = await _preference_map(db, user_id, identities)
        now = _now()
        frozen_items = []
        for item in identities:
            product_key, signature, _ = build_image_preference_identity(item)
            view = _item_view(item, states.get(item.order_item_id), preferences.get((product_key, signature)))
            frozen_items.append({
                **states.get(item.order_item_id, {}),
                "order_item_id": item.order_item_id,
                "product_key": preparation_assignment_product_key(item),
                "product_id": _text(getattr(item, "product_id", None)) or None,
                "parent_product_id": _text(
                    getattr(item, "parent_product_id", None)
                ) or None,
                "variant_id": _text(getattr(item, "variant_id", None)) or None,
                "source_item_id": _text(
                    getattr(getattr(item, "source", None), "source_order_item_id", None)
                ) or None,
                "product_name": _text(getattr(item, "name", None)) or "منتج",
                "sku": _text(getattr(item, "sku", None)) or None,
                "barcode": _text(getattr(item, "barcode", None)) or None,
                "options": [
                    option.model_dump(mode="json")
                    for option in (getattr(item, "options", None) or [])
                ],
                "quantity": int(getattr(item, "quantity", 1) or 1),
                "direct_assembly_piece_ids": (
                    [
                        "direct_" + hashlib.sha256(
                            (
                                f"{order.order_number}:"
                                f"{item.order_item_id}:{unit_index}"
                            ).encode("utf-8")
                        ).hexdigest()[:32]
                        for unit_index in range(
                            1,
                            int(getattr(item, "quantity", 1) or 1) + 1,
                        )
                    ]
                    if _text(
                        states.get(item.order_item_id, {}).get(
                            "preparation_route"
                        )
                    ) == DIRECT_ASSEMBLY_ROUTE
                    else []
                ),
                "specifications_snapshot": order_item_specifications(item),
                "review_status": "reviewed",
                "selected_image_url": view["selected_image_url"],
                "selected_image_source": view["selected_image_source"],
                "preparation_note": view["preparation_note"],
                "internal_note": view["internal_note"],
                "reviewed_at": now,
                "reviewed_by": actor_id,
                "reviewed_by_name": _text(reviewer.get("name") or reviewer.get("email")),
                "revision": int(states.get(item.order_item_id, {}).get("revision") or 0) + 1,
            })

        from order_review_completion import complete_local_review_operation

        async def load_current(scoped):
            return await get_order(MongoOrderRepository(scoped), user_id=user_id,
                                   order_number=order.order_number)

        async def sync_current(current):
            return await _sync_salla_reviewed(db, user_id, current)

        async def instructions(scoped):
            await enforce_stage_instructions(
                scoped, user_id=user_id, order_number=order.order_number,
                stage="pending_review", actor_id=actor_id, order_wide=True,
            )

        # New approval requires fresh provider eligibility, but remains local:
        # no Salla status write, canonical refresh or downstream auto-routing.
        # Completed/readback retries returned above and must not replay approval.
        from review_salla_pending_guard import verify_salla_pending
        await verify_salla_pending(
            db, user_id=user_id, order_number=order.order_number,
            source=source_snapshot, call_salla=call_salla,
        )
        result = await complete_local_review_operation(
            db, user_id=user_id, actor_id=actor_id,
            actor_name=_text(reviewer.get("name") or reviewer.get("email")),
            order=order, workflow=workflow, frozen_items=frozen_items,
            revision=revision, load_order=load_current, sync_salla=sync_current,
            enforce_instructions=instructions, source_snapshot=source_snapshot,
            approved_acceptance=approved_acceptance,
            approval_token=payload.approval_token,
            approved_identities=identities,
            readback_binding=readback_binding,
            session_context=session_context,
            reapprove_operation_id=payload.reapprove_operation_id,
            expected_acceptance_fingerprint=payload.expected_acceptance_fingerprint,
        )
        from review_direct_preparation_sync import reconcile_direct_preparation_after_review
        result = await reconcile_direct_preparation_after_review(
            db, user_id=user_id, order_number=order.order_number, actor=reviewer, result=result)
        if result.get("confirmation_pending"):
            from fastapi.responses import JSONResponse
            return JSONResponse(status_code=202, content=result)
        return result

    @router.post("/{order_number}/complete")
    async def complete_review(order_number: str, payload: CompleteReviewRequest,
                              user: dict = Depends(current_user)):
        from pymongo.errors import PyMongoError
        try:
            return await _complete_review_impl(order_number, payload, user)
        except PyMongoError:
            if payload.readback_contract_version != 2:
                raise
            raise HTTPException(503, headers={"Cache-Control": "no-store"}, detail={
                "code": "review_completion_outcome_unknown", "state": "unknown",
                "retry_post": False, "reconcile": "get_only"}) from None
        except HTTPException as exc:
            if payload.readback_contract_version == 2:
                exc.headers = {**(exc.headers or {}), "Cache-Control": "no-store"}
            raise

    return router
