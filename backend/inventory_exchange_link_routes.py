"""Owner-only immutable linkage; physical/financial operations stay separate."""
from fastapi import APIRouter, Depends, Query, Response

from inventory_exchange_link import LinkRequest, bind_replacement, context


def make_inventory_exchange_link_router(db, current_user):
    router = APIRouter(prefix="/inventory-v2/exchanges", tags=["inventory-exchange-link"])

    @router.get("/{case_id}/context")
    async def link_context(case_id: str, response: Response,
                           replacement_order_number: str | None = Query(None, min_length=1, max_length=256),
                           user=Depends(current_user)):
        response.headers["Cache-Control"] = "private, no-store"
        return await context(db, user, case_id, replacement_order_number)

    @router.post("/{case_id}/replacement-link")
    async def link_replacement(case_id: str, request: LinkRequest, response: Response,
                               user=Depends(current_user)):
        response.headers["Cache-Control"] = "private, no-store"
        return await bind_replacement(db, user, case_id, request)

    return router
