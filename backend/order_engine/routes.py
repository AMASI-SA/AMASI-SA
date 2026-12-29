"""Read-only HTTP routes for the Mezan Order Engine."""
from __future__ import annotations

import hashlib
import json

from datetime import datetime, timezone
from typing import Any, Callable, Optional

from fastapi import Response, APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict

from salla_integration.order_commerce_enrichment import enrich_single_order_commerce
from web_page_access import ORDERS_PAGE, delegated_page_owner
from .address_diagnostic import build_order_address_diagnostic
from .campaign_enrichment import enrich_order_campaigns
from .campaign_hover import install_campaign_hover_route
from .city_enrichment import enrich_order_cities
from .commerce_diagnostic import build_order_commerce_diagnostic
from .customer_history import get_customer_history
from .filter_summary import (
    build_order_filter_summary,
    build_order_status_diagnostic,
)
from .gift_db_enrichment import enrich_order_gifts
from .gift_diagnostic import build_gift_diagnostic
from .gift_enrichment import enrich_single_order_gift
from .models import OrderDTO
from .product_image_enrichment import enrich_order_item_images
from .recipient_enrichment import enrich_order_recipients
from .repository import MongoOrderRepository, OrderRepository
from .salla_refresh import refresh_order_from_salla
from .service import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    InvalidOrderCursorError,
    OrderNotFoundError,
    get_order,
    list_orders,
)
from .search import search_orders
from .preparation_tracking import install_preparation_tracking_read_route


class OrderListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[OrderDTO]
    next_cursor: Optional[str] = None
    limit: int
    skipped_invalid: int = 0
    result_summary: Optional[dict[str, Any]] = None


class CustomerHistoryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_found: bool
    normalized_mobile: Optional[str] = None
    current_order: OrderDTO
    previous_orders: list[OrderDTO]
    previous_order_count: int = 0
    scanned_orders: int = 0
    scan_complete: bool = False


class ExactStatusCard(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    label: str
    count: int = 0


class OrderFilterSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    total: int = 0
    status_cards: list[ExactStatusCard]
    status_counts: dict[str, int]


def _is_owner(user: Any) -> bool:
    if not isinstance(user, dict):
        return False
    role = str(user.get("role") or "").strip().lower()
    return role == "owner" or user.get("is_owner") is True


def _require_owner(user: Any) -> dict:
    if not _is_owner(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "owner_only",
                "message": "هذه الصفحة متاحة للمالك فقط.",
            },
        )
    return user


def make_order_engine_router(
    db: Any,
    current_user: Callable,
    *,
    repository_factory: Callable[[Any], OrderRepository] = MongoOrderRepository,
    customer_history_salla_request: Optional[Callable] = None,
) -> APIRouter:
    router = APIRouter(prefix="/orders-v2", tags=["order-engine"])
    # Fixed path must precede the dynamic /{order_number} route.
    install_campaign_hover_route(router, db, current_user)

    def repository() -> OrderRepository:
        return repository_factory(db)

    @router.get("", response_model=OrderListResponse)
    async def list_order_rows(
        limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
        cursor: Optional[str] = Query(default=None),
        status_group: Optional[str] = Query(default=None),
        status_exact: Optional[str] = Query(default=None),
        q: Optional[str] = Query(default=None, max_length=200),
        product: Optional[str] = Query(default=None, max_length=200),
        sku: Optional[str] = Query(default=None, max_length=120),
        payment_status: Optional[str] = Query(default=None, max_length=80),
        provider: Optional[str] = Query(default=None, max_length=40),
        campaign: Optional[str] = Query(default=None, max_length=300),
        campaign_id: Optional[str] = Query(default=None, max_length=160),
        ad_squad: Optional[str] = Query(default=None, max_length=300),
        ad_squad_id: Optional[str] = Query(default=None, max_length=160),
        ad: Optional[str] = Query(default=None, max_length=300),
        ad_id: Optional[str] = Query(default=None, max_length=160),
        utm: Optional[str] = Query(default=None, max_length=300),
        attribution_status: Optional[str] = Query(default=None, pattern="^(matched|unattributed|conflicted)$"),
        created_from: Optional[str] = Query(default=None),
        created_to: Optional[str] = Query(default=None),
        baseline_cutoff_at: Optional[str] = Query(default=None),
        user: dict = Depends(current_user),
    ) -> OrderListResponse:
        owner_id = await delegated_page_owner(db, user, ORDERS_PAGE)
        if owner_id is None:
            owner_id = str(_require_owner(user)["id"])

        combined_filters = {
            "q": q, "product": product, "sku": sku, "status": status_exact,
            "payment_status": payment_status, "provider": provider, "campaign": campaign,
            "campaign_id": campaign_id, "ad_squad": ad_squad, "ad_squad_id": ad_squad_id,
            "ad": ad, "ad_id": ad_id, "utm": utm, "attribution_status": attribution_status,
            "created_from": created_from, "created_to": created_to,
            "baseline_cutoff_at": baseline_cutoff_at,
        }
        advanced = any(value for key, value in combined_filters.items() if key != "status")
        if advanced:
            signature = hashlib.sha256(json.dumps(combined_filters, sort_keys=True).encode()).hexdigest()[:16]
            offset = 0
            if cursor:
                parts = cursor.split(":")
                if len(parts) != 3 or parts[:2] != ["search", signature] or not parts[2].isdigit():
                    raise HTTPException(400, "مؤشر البحث غير صالح؛ أعد البحث.")
                offset = int(parts[2])
            try:
                result = await search_orders(repository(), user_id=owner_id, filters=combined_filters)
            except TimeoutError:
                raise HTTPException(503, "استغرق البحث وقتًا أطول من المتاح؛ حاول مرة أخرى.")
            enriched_items = await enrich_order_campaigns(db, user_id=owner_id, orders=result.items[offset:offset + limit])
            next_search_cursor = f"search:{signature}:{offset + limit}" if offset + limit < len(result.items) else None
            return OrderListResponse(items=enriched_items, next_cursor=next_search_cursor, limit=limit, result_summary=result.summary)

        try:
            page = await list_orders(
                repository(),
                user_id=owner_id,
                limit=limit,
                cursor=cursor,
                status_group=status_group,
                status_exact=status_exact,
            )
        except InvalidOrderCursorError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "invalid_orders_cursor",
                    "message": "مؤشر تحميل الطلبات غير صالح.",
                },
            ) from exc

        enriched_items = await enrich_order_cities(
            db,
            user_id=owner_id,
            orders=page.items,
        )
        enriched_items = await enrich_order_gifts(
            db,
            user_id=owner_id,
            orders=enriched_items,
        )
        enriched_items = await enrich_order_campaigns(
            db,
            user_id=owner_id,
            orders=enriched_items,
        )
        enriched_items = await enrich_order_recipients(
            db,
            user_id=owner_id,
            orders=enriched_items,
        )
        return OrderListResponse(
            items=enriched_items,
            next_cursor=page.next_cursor,
            limit=limit,
            skipped_invalid=page.skipped_invalid,
        )

    @router.get(
        "/latest-sold-products",
        response_model=OrderListResponse,
    )
    async def list_latest_sold_product_rows(
        limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
        cursor: Optional[str] = Query(default=None),
        user: dict = Depends(current_user),
    ) -> OrderListResponse:
        """Return latest order items without dashboard-only enrichments."""
        owner = _require_owner(user)
        owner_id = str(owner["id"])
        try:
            page = await list_orders(
                repository(),
                user_id=owner_id,
                limit=limit,
                cursor=cursor,
            )
        except InvalidOrderCursorError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "invalid_orders_cursor",
                    "message": "مؤشر تحميل الطلبات غير صالح.",
                },
            ) from exc

        flat_items = [
            item
            for order in page.items
            for item in order.items
        ]
        enriched_flat_items = await enrich_order_item_images(
            db,
            user_id=owner_id,
            items=flat_items,
        )
        enriched_orders: list[OrderDTO] = []
        item_offset = 0
        for order in page.items:
            item_count = len(order.items)
            enriched_orders.append(
                order.model_copy(
                    update={
                        "items": enriched_flat_items[
                            item_offset:item_offset + item_count
                        ]
                    }
                )
            )
            item_offset += item_count

        return OrderListResponse(
            items=enriched_orders,
            next_cursor=page.next_cursor,
            limit=limit,
            skipped_invalid=page.skipped_invalid,
        )

    @router.get(
        "/{order_number}/customer-history",
        response_model=CustomerHistoryResponse,
    )
    async def get_order_customer_history(
        order_number: str,
        user: dict = Depends(current_user),
    ) -> CustomerHistoryResponse:
        owner = _require_owner(user)
        try:
            result = await get_customer_history(
                repository(),
                db=db,
                user_id=str(owner["id"]),
                order_number=str(order_number),
                **(
                    {"salla_request": customer_history_salla_request}
                    if customer_history_salla_request is not None
                    else {}
                ),
            )
        except OrderNotFoundError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "order_not_found",
                    "order_number": str(order_number),
                },
            ) from exc

        return CustomerHistoryResponse(
            customer_found=result.customer_found,
            normalized_mobile=result.normalized_mobile,
            current_order=result.current_order,
            previous_orders=result.previous_orders,
            previous_order_count=len(result.previous_orders),
            scanned_orders=result.scanned_orders,
            scan_complete=result.scan_complete,
        )

    @router.get(
        "/filters/summary",
        response_model=OrderFilterSummaryResponse,
    )
    async def get_filter_summary(
        user: dict = Depends(current_user),
    ) -> OrderFilterSummaryResponse:
        owner_id = await delegated_page_owner(db, user, ORDERS_PAGE)
        if owner_id is None:
            owner_id = str(_require_owner(user)["id"])
        summary = await build_order_filter_summary(db, user_id=owner_id)
        return OrderFilterSummaryResponse(**summary)

    @router.get("/filters/status-diagnostic")
    async def get_status_diagnostic(
        sample_limit: int = Query(default=100, ge=1, le=200),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        owner = _require_owner(user)
        return await build_order_status_diagnostic(
            db,
            user_id=str(owner["id"]),
            sample_limit=sample_limit,
        )

    @router.get("/diagnostics/address/{order_number}")
    async def get_address_diagnostic(
        order_number: str,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        owner = _require_owner(user)
        return await build_order_address_diagnostic(
            db,
            user_id=str(owner["id"]),
            order_number=str(order_number),
        )

    @router.get("/diagnostics/commerce/{order_number}")
    async def get_commerce_diagnostic(
        order_number: str,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        owner = _require_owner(user)
        return await build_order_commerce_diagnostic(
            db,
            user_id=str(owner["id"]),
            order_number=str(order_number),
        )

    @router.get("/diagnostics/gift/{order_number}")
    async def get_order_gift_diagnostic(
        order_number: str,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        owner = _require_owner(user)
        return await build_gift_diagnostic(
            db,
            user_id=str(owner["id"]),
            order_number=str(order_number),
        )

    @router.post("/actions/enrich-commerce/{order_number}")
    async def enrich_order_commerce(
        order_number: str,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        owner = _require_owner(user)
        result = await enrich_single_order_commerce(
            db,
            user_id=str(owner["id"]),
            order_number=str(order_number),
        )
        if not result.get("ok"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=result,
            )
        return result

    @router.post("/actions/enrich-gift/{order_number}")
    async def enrich_order_gift(
        order_number: str,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        owner = _require_owner(user)
        result = await enrich_single_order_gift(
            db,
            user_id=str(owner["id"]),
            order_number=str(order_number),
        )
        if not result.get("ok"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=result,
            )
        return result

    @router.get("/{order_number}/stock-route-observation")
    async def observe_stock_route(order_number: str, response: Response, user: dict = Depends(current_user)):
        from stock_route_observation import stock_route_observation
        owner = str(_require_owner(user)["id"])
        response.headers["Cache-Control"] = "private, no-store"
        try:
            order = await get_order(repository(), user_id=owner, order_number=order_number)
        except OrderNotFoundError as error:
            raise HTTPException(404, detail={"code": "order_not_found"}) from error
        return {"reason": await stock_route_observation(db, owner, order)}

    @router.post(
        "/{order_number}/refresh-from-salla",
        summary="Refresh one order from Salla Order Details",
    )
    async def refresh_one_order_from_salla(
        order_number: str,
        force: bool = Query(default=True),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        if user.get("_session_client") == "amasi_mobile":
            from mobile_order_refresh import refresh_mobile_order
            return await refresh_mobile_order(db, user, order_number, page="app.page.orders")
        owner = _require_owner(user)
        result = await refresh_order_from_salla(
            db,
            str(owner["id"]),
            str(order_number),
            force=bool(force),
        )

        if result.get("ok") and result.get("found"):
            owner_id = str(owner["id"])

            async def authorize(scoped):
                live = await scoped.users.find_one({"id": owner_id})
                _require_owner(live)
                if live.get("disabled") or live.get("is_active") is False or live.get("deleted_at"):
                    raise HTTPException(403, detail={"code": "order_refresh_actor_unavailable"})

            from preparation_refresh_recovery import recover_preparation_after_refresh
            return await recover_preparation_after_refresh(
                db, user_id=owner_id, order_number=str(order_number).strip(),
                actor=owner, result=result, authorize=authorize,
            )

        if result.get("ok") and not result.get("found"):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    **result,
                    "message": "لم يتم العثور على الطلب في سلة.",
                },
            )

        if result.get("needs_reauth"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    **result,
                    "message": "صلاحية قراءة الطلبات في سلة تحتاج إعادة تفويض المتجر.",
                },
            )

        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={
                **result,
                "message": result.get("message") or "تعذّر تحديث الطلب من سلة.",
            },
        )

    @router.post("/{order_number}/read")
    async def mark_order_read(
        order_number: str,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        owner = _require_owner(user)
        owner_id = str(owner["id"])
        normalized = str(order_number or "").strip()
        if not normalized:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "order_number_required"},
            )

        read_at = datetime.now(timezone.utc).isoformat()
        result = await db.unified_orders.update_one(
            {"user_id": owner_id, "order_number": normalized},
            {
                "$set": {
                    "mezan_read_at": read_at,
                    "mezan_read_by": owner_id,
                }
            },
        )
        if not result.matched_count:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "order_not_found",
                    "order_number": normalized,
                },
            )
        return {
            "ok": True,
            "order_number": normalized,
            "read": True,
            "read_at": read_at,
            "source": "mezan_local",
        }

    @router.post("/{order_number}/shipping-label")
    @router.post("/{order_number}/shipping-label/refresh")
    async def retired_order_shipping_label(order_number: str, user: dict = Depends(current_user)):
        _require_owner(user)
        raise HTTPException(410, detail={"code": "shipping_label_route_retired"})

    @router.get("/{order_number}/profitability")
    async def order_profitability(order_number: str, user: dict = Depends(current_user)):
        from order_profitability_summary import build_order_profitability_summary
        owner = _require_owner(user)
        return await build_order_profitability_summary(db, str(owner["id"]), order_number)

    @router.get("/{order_number}", response_model=OrderDTO)
    async def get_order_row(
        order_number: str,
        user: dict = Depends(current_user),
    ) -> OrderDTO:
        owner = _require_owner(user)
        owner_id = str(owner["id"])

        try:
            order = await get_order(
                repository(),
                user_id=owner_id,
                order_number=order_number,
            )
            enriched = await enrich_order_cities(
                db,
                user_id=owner_id,
                orders=[order],
            )
            enriched = await enrich_order_gifts(
                db,
                user_id=owner_id,
                orders=enriched,
            )
            enriched = await enrich_order_campaigns(
                db,
                user_id=owner_id,
                orders=enriched,
            )
            enriched = await enrich_order_recipients(
                db,
                user_id=owner_id,
                orders=enriched,
            )
            return enriched[0]
        except OrderNotFoundError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "order_not_found",
                    "order_number": str(order_number),
                },
            ) from exc

    install_preparation_tracking_read_route(
        router, db=db, current_user=current_user, require_owner=_require_owner,
        get_order=get_order, repository=repository, not_found_error=OrderNotFoundError,
    )
    return router
