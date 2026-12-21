"""Explicit owner-only historical review; not a native delivery action."""
from typing import Literal

from fastapi import Depends
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator
from starlette.requests import Request

from operational_balance_store import fail
from operational_driver_delivery_adoption import created_boundary, fee_amount
from operational_visible_report_read import run_visible_report_read


class CashCollection(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    order_number: str = Field(pattern=r'^\d{1,30}$')
    amount: str = Field(pattern=r'^\d+\.\d{2}$', max_length=12)
    physical_collection_confirmed: StrictBool
    not_remitted: StrictBool

    @field_validator('physical_collection_confirmed', 'not_remitted')
    @classmethod
    def explicit_cash(cls, value):
        if value is not True:
            raise ValueError('explicit original cash collection and unremitted confirmation required')
        return value


class PreviewInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    order_numbers: list[str] = Field(min_length=1, max_length=50)
    driver_id: str = Field(min_length=1, max_length=300)
    amount: str = Field(min_length=1, max_length=12)
    created_from: str = Field(pattern=r'^\d{4}-\d{2}-\d{2}$')
    expected_session_scope: str = Field(pattern=r'^[a-f0-9]{64}$')
    visible: Literal[True]
    cash_collections: list[CashCollection] = Field(default_factory=list, max_length=10)
    adoption_kind: Literal['missing_driver', 'existing_assignment'] = 'missing_driver'

    @model_validator(mode='after')
    def original_assignment_fee_only(self):
        if self.adoption_kind == 'existing_assignment' and self.cash_collections:
            raise ValueError('original assignment fee review cannot inherit cash collection authority')
        return self

    @field_validator('cash_collections')
    @classmethod
    def unique_cash_orders(cls, value):
        numbers = [row.order_number for row in value]
        if len(set(numbers)) != len(numbers) or any(not n.isascii() for n in numbers):
            raise ValueError('select unique original cash orders')
        return sorted(value, key=lambda row: row.order_number)

    @field_validator('order_numbers')
    @classmethod
    def exact_numbers(cls, value):
        if len(set(value)) != len(value) or any(not n.isascii() or not n.isdigit() or not 1 <= len(n) <= 30 for n in value):
            raise ValueError('select unique order numbers')
        return sorted(value)

    @field_validator('amount')
    @classmethod
    def exact_fee(cls, value):
        return fee_amount(value)

    @field_validator('created_from')
    @classmethod
    def exact_day(cls, value):
        created_boundary(value)
        return value

    @field_validator('visible', mode='before')
    @classmethod
    def exact_visible(cls, value):
        if value is not True:
            raise ValueError('visible review required')
        return value


class ConfirmInput(PreviewInput):
    request_id: str = Field(min_length=8, max_length=120)
    expected_preview_hash: str = Field(pattern=r'^[a-f0-9]{64}$')
    evidence_ref: str = Field(min_length=3, max_length=500)
    confirm_delivery_fee_and_previous_payments: Literal[True]

    @field_validator('confirm_delivery_fee_and_previous_payments', mode='before')
    @classmethod
    def exact_confirmation(cls, value):
        if value is not True:
            raise ValueError('explicit delivery, fee and previous payment review required')
        return value


def _request_body(payload):
    body = payload.model_dump()
    if body['adoption_kind'] == 'missing_driver':
        body.pop('adoption_kind')  # Retain pre-existing default request/replay fingerprints.
    return body


def attach_driver_adoption_routes(router, db, current_user, scope, guarded):
    async def same(user, owner, actor):
        fresh, fresh_owner, _ = await scope(db, user, 'bank_manage')
        if (fresh_owner, fresh['id']) != (owner, actor):
            fail('operational_actor_scope_changed', 'تغير الحساب؛ أعد المعاينة.', 403)

    @router.post('/driver-delivery-adoptions/preview')
    async def preview_driver_adoption(payload: PreviewInput, request: Request, user=Depends(current_user)):
        from operational_driver_adoption_service import preview
        async def read_page():
            actor, owner, _ = await scope(db, user, 'bank_manage')
            result = await preview(db, owner, actor['id'], _request_body(payload))
            await same(user, owner, actor['id'])
            return result
        return await run_visible_report_read(request, read_page)

    @router.post('/driver-delivery-adoptions/confirm')
    async def confirm_driver_adoption(payload: ConfirmInput, user=Depends(guarded('bank_manage'))):
        from operational_driver_adoption_service import confirm
        actor, owner, _ = await scope(db, user, 'bank_manage')
        return await confirm(db, owner, actor['id'], _request_body(payload))

    return router
