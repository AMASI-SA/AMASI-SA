"""Authenticated offline workspace; intentionally exposes no live operation."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import PyMongoError

from .contract import ContractError, ReviewConflict
from .demo import SCENARIOS, run_demo
from .store import StagingStore

PAGE_ID = "marketplace.hub"
Channel = Literal["amazon_sa", "noon_ksa", "trendyol_ksa"]


class StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class ProposalLabBody(StrictBody):
    pass


class AccountBody(StrictBody):
    channel: Channel
    seller_id: str = Field(min_length=1, max_length=80)
    display_name: str = Field(min_length=1, max_length=80)


class DemoBody(StrictBody):
    channel: Channel
    seller_id: str = Field(min_length=1, max_length=80)
    scenario: str = Field(default="baseline", min_length=1, max_length=40)


class ComponentBody(StrictBody):
    component_sku: str = Field(min_length=1, max_length=200)
    units: int = Field(ge=1, le=10000)


class MappingBody(StrictBody):
    channel: Channel
    seller_id: str = Field(min_length=1, max_length=80)
    seller_sku: str = Field(min_length=1, max_length=200)
    variant_id: str | None = Field(default=None, min_length=1, max_length=200)
    listing_id: str | None = Field(default=None, min_length=1, max_length=200)
    mezan_product_id: str = Field(min_length=1, max_length=200)
    mezan_variant_id: str | None = Field(default=None, min_length=1, max_length=200)
    components: list[ComponentBody] = Field(default_factory=list, max_length=30)


class ReviewBody(StrictBody):
    channel: Channel
    seller_id: str = Field(min_length=1, max_length=80)
    external_order_id: str = Field(min_length=1, max_length=200)
    event_id: str = Field(min_length=1, max_length=200)
    expected_revision: int = Field(ge=1)
    decision: Literal["retain_confirmed"]
    note: str = Field(min_length=1, max_length=500)


async def actor_scope(db, user, *, write=False):
    if not isinstance(user, dict) or not user.get("id") or any((
        user.get("disabled") is True, user.get("is_active") is False, bool(user.get("deleted_at"))
    )):
        raise HTTPException(403, detail={"code": "marketplace_access_required"})
    # current_user supplies the persisted identity. Client is_owner is no authority.
    if user.get("role") == "owner":
        return str(user["id"]), True
    from web_page_access import configured_page_modes, require_page_mode
    modes = configured_page_modes(user)
    if modes is None:
        raise HTTPException(403, detail={"code": "marketplace_page_grant_required"})
    require_page_mode(modes, PAGE_ID, write=write)
    owner_id = str(user.get("created_by") or "").strip()
    owner = await db.users.find_one({"id": owner_id, "role": "owner"},
                                    {"id": 1, "disabled": 1, "is_active": 1, "deleted_at": 1})
    if not owner or owner.get("disabled") is True or owner.get("is_active") is False or owner.get("deleted_at"):
        raise HTTPException(403, detail={"code": "marketplace_owner_unavailable"})
    return owner_id, modes.get(PAGE_ID) == "write"


def make_marketplace_hub_router(db, current_user):
    router = APIRouter(prefix="/marketplace-hub", tags=["marketplace-hub-staging"])
    store = StagingStore(db)
    initialized = False

    async def access(response: Response, user=Depends(current_user)):
        response.headers["Cache-Control"] = "private, no-store"
        return await actor_scope(db, user)

    async def writer(response: Response, user=Depends(current_user)):
        response.headers["Cache-Control"] = "private, no-store"
        return await actor_scope(db, user, write=True)

    async def execute(operation):
        nonlocal initialized
        try:
            if not initialized:
                await store.initialize()
                initialized = True
            return await operation()
        except ReviewConflict as exc:
            raise HTTPException(409, detail={"code": str(exc)}) from None
        except ContractError as exc:
            raise HTTPException(400, detail={"code": str(exc)}) from None
        except PyMongoError:
            raise HTTPException(503, detail={"code": "marketplace_staging_unavailable"},
                                headers={"Retry-After": "2"}) from None

    @router.get("/overview")
    async def overview(actor=Depends(access)):
        result = await execute(lambda: store.overview(actor[0]))
        return {**result, "can_manage": actor[1], "scenarios": list(SCENARIOS)}

    @router.get("/orders")
    async def orders(channel: Channel | None = None, seller_id: str | None = None, actor=Depends(access)):
        return await execute(lambda: store.list_orders(actor[0], channel, seller_id))

    @router.post("/accounts")
    async def register(body: AccountBody, actor=Depends(writer)):
        return await execute(lambda: store.register_account(actor[0], **body.model_dump()))

    @router.post("/mappings")
    async def mapping(body: MappingBody, actor=Depends(writer)):
        return await execute(lambda: store.put_mapping(actor[0], body.model_dump()))

    @router.post("/demo")
    async def demo(body: DemoBody, actor=Depends(writer)):
        result = await execute(lambda: run_demo(store, actor[0], body.channel, body.seller_id, body.scenario))
        return {**result, "can_manage": actor[1]}

    @router.post("/reviews/resolve")
    async def resolve(body: ReviewBody, actor=Depends(writer), user=Depends(current_user)):
        return await execute(lambda: store.resolve_review(actor[0], body.model_dump(), actor_id=str(user["id"])))

    from .lab import ProposalLab
    from .providers.base import ProviderReadError
    lab = ProposalLab(db)

    @router.get("/proposals/overview")
    async def proposal_overview(actor=Depends(access)):
        return {"mode": "synthetic_proposal_lab", "result": await execute(lambda: lab.latest(actor[0])), "can_manage": actor[1]}

    @router.post("/proposals/demo")
    async def proposal_demo(body: ProposalLabBody, actor=Depends(writer)):
        try:
            result = await execute(lambda: lab.run(actor[0]))
            return {**result, "can_manage": actor[1]}
        except ProviderReadError:
            raise HTTPException(503, detail={"code": "marketplace_lab_fixture_unavailable"}) from None

    @router.get("/fulfillment/preview")
    async def fulfillment_preview(request: Request, actor=Depends(access)):
        if request.query_params or await request.body():
            raise HTTPException(422, detail={"code": "marketplace_fixed_preview_has_no_inputs"})
        from .fulfillment import build_fulfillment_demo
        try:
            # A pure fixed preview: do not initialize staging, write a lab pool,
            # resolve account credentials or call an operational service.
            return {**build_fulfillment_demo(), "can_manage": actor[1]}
        except ContractError:
            raise HTTPException(503, detail={"code": "marketplace_fulfillment_preview_unavailable"}) from None

    @router.get("/catalog/preview")
    async def catalog_preview(request: Request, actor=Depends(access)):
        if request.query_params or await request.body():
            raise HTTPException(422, detail={"code": "marketplace_fixed_preview_has_no_inputs"})
        from .catalog_batch import build_catalog_demo
        try:
            return {**build_catalog_demo(), "can_manage": actor[1]}
        except ContractError:
            raise HTTPException(503, detail={"code": "marketplace_catalog_preview_unavailable"}) from None

    from .readonly_routes import make_readonly_router
    router.include_router(make_readonly_router(db, current_user))
    return router
