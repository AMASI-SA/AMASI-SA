"""Owner-only saved-monitor API. Never starts source checks, refreshes, or posting."""
from fastapi import Depends, Query, Response
from starlette.requests import Request

from operational_balance_store import fail
from operational_visible_report_read import run_visible_report_read
from operational_monitor_read_model import CATEGORIES, overview, section


def attach_monitoring_routes(router, db, current_user, scope):
    async def owner_scope(user):
        actor, owner, source = await scope(db, user, "workspace")
        if source != "mezan2" or actor.get("role") != "owner" or actor.get("id") != owner:
            fail("operational_monitor_owner_required", "إدارة المراقبة متاحة للمالك فقط", 403)
        return actor["id"], owner

    async def checked_read(user, get_result):
        actor_id, owner = await owner_scope(user)
        value = await get_result(owner)
        if await owner_scope(user) != (actor_id, owner):
            fail("operational_monitor_owner_changed", "تغيرت جلسة المراقبة", 409)
        return value

    @router.get("/workspace/monitoring")
    async def monitoring_overview(request: Request, response: Response, user=Depends(current_user)):
        response.headers["Cache-Control"] = "no-store"
        return await run_visible_report_read(
            request, lambda: checked_read(user, lambda owner: overview(db, owner)))

    @router.get("/workspace/monitoring/{category}")
    async def monitoring_category(request: Request, response: Response, category: str,
                                  offset: int = Query(0, ge=0, le=10000),
                                  limit: int = Query(25, ge=1, le=25),
                                  user=Depends(current_user)):
        response.headers["Cache-Control"] = "no-store"
        if category not in CATEGORIES:
            fail("operational_monitor_category_invalid", "قسم المراقبة غير معروف", 404)
        return await run_visible_report_read(
            request, lambda: checked_read(
                user, lambda owner: section(db, owner, category, offset, limit)))

    @router.get("/workspace/monitoring/orders/native-salla-gaps")
    async def monitoring_original_salla_gaps(
            request: Request, response: Response,
            user=Depends(current_user)):
        """Saved original Salla source membership only, never a paid-order journal."""
        response.headers["Cache-Control"] = "no-store"
        from operational_monitor_native_salla_audit_read import saved_native_salla_gaps
        return await run_visible_report_read(
            request, lambda: checked_read(
                user, lambda owner: saved_native_salla_gaps(db, owner)))

    return router
