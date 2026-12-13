"""Owner-only, default-off preview of existing recorded accounting balances.

This endpoint adds no source scan, financial eligibility check, posting stage,
refresh, paid-order discovery or monitoring dependency to an ordinary report.
It is opt-in and uses the same owner-scoped, integrity-checked saved financial
snapshot as the established report reader. It does NOT replace the current
financial-position response or its coverage semantics.
"""
from __future__ import annotations

import os
from fastapi import Depends, Response
from fastapi.responses import JSONResponse
from starlette.requests import Request

FLAG = "MEZAN_RECORDED_SCOPE_PREVIEW_ENABLED"


def attach_recorded_scope_preview(router, db, current_user, scope):
    from operational_balance_store import fail, digest
    from operational_visible_report_read import run_visible_report_read

    async def owner(user):
        actor, merchant, source = await scope(db, user, "reports")
        if (actor.get("role") != "owner" or actor.get("id") != merchant
                or source != "mezan2"):
            fail("recorded_scope_preview_owner_required",
                 "معاينة الأرصدة المسجلة متاحة للمالك عبر ميزان فقط", 403)
        return actor["id"], merchant

    async def calculate(user):
        actor_id, merchant = await owner(user)
        from operational_financial_position_state import (
            read_financial_position_state, require_current_snapshot)
        from operational_balance_service import accounting_inactive
        from operational_financial_activity_runtime import prepare_in_thread
        from operational_recorded_scope_projection import recorded_scope_projection
        state = await read_financial_position_state(db, merchant)
        if state.get("status") != "active":
            fail("recorded_scope_preview_inactive",
                 "الأرصدة التشغيلية غير نشطة", 409)
        await accounting_inactive(db, merchant)

        def build():
            from operational_balance_service import report
            saved = report(state, provider_balances_sar=True,
                           ad_balances_sar=True, provider_balances_net=True)
            return recorded_scope_projection(saved)

        result = await prepare_in_thread(build)
        if await owner(user) != (actor_id, merchant):
            fail("recorded_scope_preview_owner_changed",
                 "تغير نطاق جلسة الأرصدة", 409)
        await require_current_snapshot(db, merchant, state)
        return {**result, "session_scope": digest([merchant, actor_id]),
                "preview_only": True, "posting_eligibility_checked": False}

    @router.get("/financial-position/recorded-scope-preview")
    async def recorded_scope_preview(request: Request, response: Response,
                                     user=Depends(current_user)):
        response.headers["Cache-Control"] = "no-store"
        if os.environ.get(FLAG) != "1":
            # FastAPI creates a *new* error response when raising an
            # HTTPException; the injected Response headers would be lost.
            # Return a private, uncacheable disabled response explicitly.
            return JSONResponse(status_code=404, headers={"Cache-Control": "no-store"},
                content={"detail": {"code": "recorded_scope_preview_disabled",
                    "message": "معاينة الأرصدة المسجلة غير مفعّلة"}})
        return await run_visible_report_read(request, lambda: calculate(user))

    return router
