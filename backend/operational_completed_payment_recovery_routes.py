"""Owner-operated verification of pending and completed signed payment events."""
from typing import Literal

from fastapi import Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import PyMongoError

from operational_balance_store import digest, fail
from operational_payment_direct_provider import InitialCaptureHold


class RecoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_session_scope: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_cutoff: str = Field(min_length=16, max_length=45)
    event_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_state: Literal["pending", "done"] = "done"
    request_id: str = Field(pattern=r"^[a-f0-9-]{32,36}$")


def attach_completed_payment_recovery(router, db, current_user, scope):
    async def authorize(user, mode):
        actor, owner, _ = await scope(db, user, mode)
        if actor.get("role") != "owner" or actor.get("id") != owner:
            fail("operational_payment_recovery_owner_required", "التحقق من التحصيل متاح للمالك فقط", 403)
        return owner

    @router.get("/payment-events/completed-recovery")
    async def get_page(response: Response, user=Depends(current_user),
                       until: str | None = Query(default=None, max_length=45),
                       after_time: str | None = Query(default=None, max_length=45),
                       after_id: str | None = Query(default=None, pattern=r"^[a-f0-9]{64}$")):
        from operational_completed_payment_recovery import page
        owner = await authorize(user, "reports")
        response.headers["Cache-Control"] = "no-store, private"
        try:
            result = await page(db, owner, until=until, after_time=after_time, after_id=after_id)
        except InitialCaptureHold as exc:
            code = str(exc)
            if code == "capture_clock_invalid":
                fail("operational_completed_payment_cursor_invalid", "تعذر التحقق من وقت الدفعة", 422)
            fail("operational_completed_payment_inactive", "التحقق المباشر غير متاح بالإعدادات الحالية", 409)
        except PyMongoError:
            fail("operational_completed_payment_unavailable", "تعذرت قراءة الدفعة", 503)
        if await authorize(user, "reports") != owner:
            fail("operational_actor_scope_changed", "تغيّر الحساب أثناء القراءة", 403)
        return {**result, "session_scope": digest([owner, owner])}

    @router.post("/payment-events/completed-recovery")
    async def recover(payload: RecoveryRequest, response: Response, user=Depends(current_user)):
        from operational_completed_payment_recovery import verify_one
        owner = await authorize(user, "move")
        response.headers["Cache-Control"] = "no-store, private"

        async def verify():
            if await authorize(user, "move") != owner or payload.expected_session_scope != digest([owner, owner]):
                fail("operational_actor_scope_changed", "تغيّر الحساب أثناء التحقق", 403)

        await verify()
        try:
            if payload.expected_state == "pending":
                from operational_pending_payment_recovery import verify_pending
                verify_one = verify_pending
            result = await verify_one(db, owner, payload.event_id, payload.request_id,
                                      expected_cutoff=payload.expected_cutoff, verify=verify)
        except InitialCaptureHold:
            fail("operational_completed_payment_inactive", "تغيّر إعداد التحقق؛ أعد قراءة الدفعة", 409)
        except PyMongoError:
            fail("operational_completed_payment_unavailable", "تعذر تأكيد النتيجة؛ اقرأ الدفعة مجددًا", 503)
        await verify()
        return {**result, "event_id": payload.event_id, "session_scope": digest([owner, owner])}
