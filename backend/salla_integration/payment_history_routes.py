"""Owner-only local configuration for confirmed historical payment codes."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from auth import account_is_disabled
from salla_order_creation.payment_history import (
    PaymentHistoryDenied, approve_payment_history, payment_history_preview, revoke_payment_history,
)

HEADERS = {"Cache-Control": "private, no-store", "Vary": "Authorization, Cookie"}


class PaymentHistoryApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    methods: list[Literal["credit_card", "mada", "bank", "cod"]] = Field(min_length=1, max_length=4)
    history_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirm_active: StrictBool


def make_payment_history_router(db, current_user):
    router = APIRouter()

    def owner(user):
        identity = user.get("id")
        if (user.get("role") != "owner" or type(identity) is not str
                or not identity.strip() or account_is_disabled(user)):
            raise HTTPException(403, detail={"code": "salla_payment_history_owner_required"}, headers=HEADERS)
        return identity

    async def run(response, action):
        response.headers.update(HEADERS)
        try:
            return await action
        except PaymentHistoryDenied as error:
            raise HTTPException(409, detail={"code": str(error)}, headers=HEADERS) from None

    @router.get("/payment-history")
    async def preview(response: Response, user: dict = Depends(current_user)):
        return await run(response, payment_history_preview(db, owner(user)))

    @router.post("/payment-history/approve")
    async def approve(body: PaymentHistoryApproval, response: Response, user: dict = Depends(current_user)):
        return await run(response, approve_payment_history(db, owner(user), **body.model_dump()))

    @router.post("/payment-history/revoke")
    async def revoke(response: Response, user: dict = Depends(current_user)):
        return await run(response, revoke_payment_history(db, owner(user)))

    return router
