"""Owner-only official read configuration; never accepts credential values."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import PyMongoError

from .contract import ContractError, ReviewConflict
from .providers.base import ProviderReadError
from .readonly import ReadBroker

Channel = Literal["amazon_sa", "noon_ksa", "trendyol_ksa"]


class StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class ConnectionBody(StrictBody):
    channel: Channel
    seller_id: str = Field(min_length=1, max_length=80)
    secret_ref: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
    warehouse_code: str | None = Field(default=None, max_length=80)
    merchant_code: str | None = Field(default=None, max_length=80)
    last_updated_after: str = Field(min_length=1, max_length=80)
    last_updated_before: str | None = Field(default=None, max_length=80)


class StopBody(StrictBody):
    channel: Channel
    expected_revision: int | None = Field(default=None, ge=0)


class PreviewBody(StrictBody):
    channel: Channel
    cursor: str | None = Field(default=None, min_length=1, max_length=8192)
    limit: int = Field(default=20, ge=1, le=50)


def make_readonly_router(db, current_user, *, broker=None):
    service = broker or ReadBroker(db)
    router = APIRouter(prefix="/readonly", tags=["marketplace-official-readonly"])

    async def owner(response: Response, user=Depends(current_user)):
        response.headers["Cache-Control"] = "private, no-store"
        if (not isinstance(user, dict) or user.get("role") != "owner" or not user.get("id")
                or user.get("disabled") is True or user.get("is_active") is False or user.get("deleted_at")):
            raise HTTPException(403, detail={"code": "marketplace_readonly_owner_required"})
        return str(user["id"])

    async def execute(operation):
        try:
            await service.initialize()
            return await operation()
        except ReviewConflict as exc:
            raise HTTPException(409, detail={"code": str(exc)}) from None
        except ContractError as exc:
            raise HTTPException(400, detail={"code": str(exc)}) from None
        except ProviderReadError as exc:
            status = 403 if exc.code in {"disabled", "permission_missing"} else 409 if exc.code == "authorization_expired" else 503
            raise HTTPException(status, detail={"code": exc.code, "retryable": exc.retryable}) from None
        except PyMongoError:
            raise HTTPException(503, detail={"code": "marketplace_readonly_unavailable"}) from None

    @router.get("/connections")
    async def connections(actor=Depends(owner)):
        return await execute(lambda: service.connections(actor))

    @router.post("/connections")
    async def configure(body: ConnectionBody, actor=Depends(owner)):
        return await execute(lambda: service.configure(actor, body.model_dump()))

    @router.post("/stop")
    async def stop(body: StopBody, actor=Depends(owner)):
        return await execute(lambda: service.stop(actor, body.channel, body.expected_revision))

    @router.post("/preview")
    async def preview(body: PreviewBody, actor=Depends(owner)):
        return await execute(lambda: service.preview(actor, body.channel, cursor=body.cursor, limit=body.limit))

    return router
