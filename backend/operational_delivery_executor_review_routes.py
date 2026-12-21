"""Explicit owner preview and replayable native executor confirmation."""
from typing import Literal

from fastapi import Depends
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.requests import Request

from operational_visible_report_read import run_visible_report_read


class PreviewInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    order_number: str = Field(pattern=r'^[0-9]{1,30}$')
    reason: str = Field(min_length=3, max_length=500)
    expected_session_scope: str = Field(pattern=r'^[a-f0-9]{64}$')
    visible: Literal[True]

    @field_validator('visible', mode='before')
    @classmethod
    def strict_visible(cls, value):
        if value is not True:
            raise ValueError('visible owner review required')
        return value


class ConfirmInput(PreviewInput):
    request_id: str = Field(min_length=8, max_length=120)
    expected_preview_hash: str = Field(pattern=r'^[a-f0-9]{64}$')
    physical_external_delivery_confirmed: Literal[True]

    @field_validator('physical_external_delivery_confirmed', mode='before')
    @classmethod
    def strict_confirmation(cls, value):
        if value is not True:
            raise ValueError('explicit actual external delivery required')
        return value


def attach_executor_review_routes(router, db, current_user, scope, guarded):
    @router.post('/delivery-executor-reviews/preview')
    async def preview_executor_review(payload: PreviewInput, request: Request, user=Depends(current_user)):
        from operational_delivery_executor_review_service import preview
        async def read():
            actor, owner, _ = await scope(db, user, 'bank_manage')
            result = await preview(db, owner, actor['id'], payload.model_dump())
            fresh, fresh_owner, _ = await scope(db, user, 'bank_manage')
            if (fresh_owner, fresh['id']) != (owner, actor['id']):
                from operational_balance_store import fail
                fail('operational_actor_scope_changed', status=403)
            return result
        return await run_visible_report_read(request, read)

    @router.post('/delivery-executor-reviews/confirm')
    async def confirm_executor_review(payload: ConfirmInput, user=Depends(guarded('bank_manage'))):
        from operational_delivery_executor_review_service import confirm
        actor, owner, _ = await scope(db, user, 'bank_manage')
        return await confirm(db, owner, actor['id'], payload.model_dump())

    return router
