"""Owner-only GET views; no correction/apply or provider-write route exists."""
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from inventory_integrity_read import SCHEMA, read_integrity
from operational_balance_store import digest
from operational_visible_report_read import run_visible_report_read


async def _scope(db, user):
    from operational_balance_routes import scope
    actor, owner, source = await scope(db, user, "workspace")
    if actor.get("role") != "owner" or source == "employee_app":
        raise HTTPException(403, detail={"code": "inventory_integrity_owner_required"})
    return actor, owner


def make_inventory_integrity_router(db, current_user):
    router = APIRouter(prefix="/inventory-v2/integrity", tags=["inventory-integrity"])

    @router.get("/context")
    async def context(response: Response, user=Depends(current_user)):
        actor, owner = await _scope(db, user)
        response.headers["Cache-Control"] = "private, no-store"
        return {"schema_version": SCHEMA, "read_only": True, "capabilities": {"view": True, "apply": False},
                "session_scope": digest([owner, actor["id"]])}

    @router.get("")
    @router.get("/", include_in_schema=False)
    async def integrity(request: Request, response: Response, user=Depends(current_user),
                        order_number: str | None = Query(None, min_length=1, max_length=180),
                        cursor: str | None = Query(None, max_length=600)):
        async def read_page():
            actor, owner = await _scope(db, user)
            result = await read_integrity(db, owner, order_number=order_number, cursor=cursor)
            fresh, fresh_owner = await _scope(db, user)
            if fresh_owner != owner or fresh["id"] != actor["id"]:
                raise HTTPException(409, detail={"code": "inventory_integrity_access_changed"})
            return result
        response.headers["Cache-Control"] = "private, no-store"
        return await run_visible_report_read(request, read_page)

    return router
