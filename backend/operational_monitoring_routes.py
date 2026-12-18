"""Owner-only saved-monitor API, plus a separately disabled read-only receipt preview.

Ordinary monitoring sections never start source checks, refresh balances or
post accounting entries. The optional owner receipt preview is guarded by
its own HTTP switch and the original native monitor read switches.
"""
import os

from fastapi import Depends, Query, Response
from starlette.requests import Request

from operational_balance_store import digest, fail
from operational_visible_report_read import run_visible_report_read
from operational_monitor_read_model import CATEGORIES, MAX_OFFSET, overview, section


def attach_monitoring_routes(router, db, current_user, scope):
    from operational_monitor_order_parties import NATIVE_CATEGORIES, SummaryCache, native_order_parties
    native_summaries = SummaryCache()
    async def owner_scope(user):
        actor, owner, source = await scope(db, user, "workspace")
        if source != "mezan2" or actor.get("role") != "owner" or actor.get("id") != owner:
            fail("operational_monitor_owner_required", "إدارة المراقبة متاحة للمالك فقط", 403)
        return actor["id"], owner

    async def checked_read(user, get_result, *, scoped=False):
        actor_id, owner = await owner_scope(user)
        value = await get_result(owner)
        if await owner_scope(user) != (actor_id, owner):
            fail("operational_monitor_owner_changed", "تغيرت جلسة المراقبة", 409)
        return {**value, "session_scope": digest([owner, actor_id]), "actor_id": actor_id} if scoped else value

    @router.get("/workspace/monitoring")
    async def monitoring_overview(request: Request, response: Response, user=Depends(current_user)):
        response.headers["Cache-Control"] = "no-store"
        return await run_visible_report_read(
            request, lambda: checked_read(user, lambda owner: overview(db, owner)))

    @router.get("/workspace/monitoring/{category}")
    async def monitoring_category(request: Request, response: Response, category: str,
                                  offset: int = Query(0, ge=0, le=MAX_OFFSET),
                                  limit: int = Query(25, ge=1, le=25),
                                  generation: str | None = Query(None, pattern=r"^[0-9a-f]{64}$"),
                                  user=Depends(current_user)):
        response.headers["Cache-Control"] = "no-store"
        if category not in CATEGORIES:
            fail("operational_monitor_category_invalid", "قسم المراقبة غير معروف", 404)
        return await run_visible_report_read(
            request, lambda: checked_read(
                user, lambda owner: section(
                    db, owner, category, offset, limit, expected_generation=generation)))

    @router.get("/workspace/monitoring/{category}/parties")
    async def monitoring_parties(
            request: Request, response: Response, category: str,
            party_key: str | None = Query(None, pattern=r"^(unattributed|[0-9a-f]{64})$"),
            offset: int = Query(0, ge=0, le=MAX_OFFSET),
            generation: str | None = Query(None, pattern=r"^[0-9a-f]{64}$"),
            user=Depends(current_user)):
        response.headers["Cache-Control"] = "no-store"
        if category not in CATEGORIES:
            fail("operational_monitor_category_invalid", "قسم المراقبة غير معروف", 404)
        if category in NATIVE_CATEGORIES:
            if party_key is not None or offset or generation is not None:
                fail("operational_monitor_native_filter_invalid", "افتح مراجعة الجهة لعرض طلباتها", 422)
            return await run_visible_report_read(request, lambda: native_order_parties(
                db, user, scope, native_summaries, category))
        from operational_monitor_party_groups import saved_party_groups
        return await run_visible_report_read(request, lambda: checked_read(
            user, lambda owner: saved_party_groups(db, owner, category, party_key=party_key,
                offset=offset, expected_generation=generation), scoped=True))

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

    @router.get("/workspace/monitoring/settlements/receipt-preview")
    async def monitoring_provider_receipt_preview(
            request: Request, response: Response,
            offset: int = Query(0, ge=0, lt=512),
            manifest_digest: str | None = Query(
                None, pattern=r"^[0-9a-f]{64}$",
            ), user=Depends(current_user)):
        """Explicit owner-click-only preview. Never mutates any finance/monitor row."""
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        from operational_monitor_provider_receipt_paging import (
            _unavailable_page, inspect_provider_receipt_page,
        )

        if offset > 0 and manifest_digest is None:
            fail("operational_monitor_receipt_continuation_invalid",
                 "يلزم مرجع الفحص السابق للانتقال إلى صفحة سندات أخرى", 422)

        async def read(owner):
            # One extra HTTP boundary: no native source read can happen when
            # this independently reviewed switch has not been activated.
            if os.environ.get("MEZAN_MONITOR_PROVIDER_RECEIPT_HTTP_PREVIEW_ENABLED") != "1":
                return _unavailable_page("receipt_preview_http_disabled", False)

            async def verify_owner():
                _, current_owner = await owner_scope(user)
                return current_owner

            return await inspect_provider_receipt_page(
                db, owner_id=owner, bound_owner_id=owner,
                authorize_owner=verify_owner, offset=offset,
                expected_manifest_digest=manifest_digest,
            )

        async def guarded_owner_read():
            try:
                return await checked_read(user, read)
            except PermissionError:
                # A source or journal permission may disappear *after* initial
                # HTTP authentication. Never leak partial receipt evidence or
                # turn that revocation into an uncaught server error.
                fail("operational_monitor_receipt_permission_revoked",
                     "تغيرت صلاحيات معاينة سندات القبض أثناء القراءة", 403)

        return await run_visible_report_read(
            request, guarded_owner_read,
        )

    return router
