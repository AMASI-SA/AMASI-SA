"""Native-owner identity controls and a service-only capability probe."""
from __future__ import annotations

import json
import math

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from .permissions import observation_scope
from .service_auth import IdentityService, ServiceIdentityError, native_owner_id

_MAX_BODY_BYTES = 4096
_PRIVATE = {"Cache-Control": "private, no-store", "Vary": "Cookie, Authorization"}


def _error(status, code):
    return HTTPException(status, detail={"code": code}, headers=_PRIVATE)


def _private(response: Response):
    response.headers.update(_PRIVATE)


def _strict_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("observatory_service_request_invalid")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError("observatory_service_request_invalid")


def _finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("observatory_service_request_invalid")
    return number


async def _json_body(request, fields):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().casefold() != "application/json":
        raise _error(415, "observatory_service_request_invalid")
    chunks, size = [], 0
    try:
        async for chunk in request.stream():
            size += len(chunk)
            if size > _MAX_BODY_BYTES:
                raise _error(413, "observatory_service_request_invalid")
            chunks.append(chunk)
        value = json.loads(b"".join(chunks), object_pairs_hook=_strict_object,
                           parse_constant=_reject_constant, parse_float=_finite_float)
    except HTTPException:
        raise
    except Exception:
        raise _error(422, "observatory_service_request_invalid") from None
    if not isinstance(value, dict) or set(value) != fields:
        raise _error(422, "observatory_service_request_invalid")
    return value


def create_identity_router(db, current_user, *, load_owner_policy, owner_is_active):
    service = IdentityService(db, load_owner_policy=load_owner_policy, owner_is_active=owner_is_active)
    router = APIRouter(prefix="/competitor-observatory", tags=["competitor-observatory"],
                       dependencies=[Depends(_private)])

    async def invoke(method, *args, **kwargs):
        try:
            return await method(*args, **kwargs)
        except ServiceIdentityError as exc:
            raise _error(exc.status_code, exc.code) from None

    async def reject_service_control(request: Request):
        if request.query_params:
            raise _error(422, "observatory_service_request_invalid")
        # Native owner Bearer JWTs continue through the application's current_user.
        # A service bearer may not inherit authority from an accompanying cookie.
        for value in request.headers.getlist("authorization"):
            parts = value.strip().split(None, 1)
            if ((len(parts) == 2 and parts[0].casefold() == "bearer" and parts[1].startswith("obsw_"))
                    or value.strip().startswith("obsw_")):
                raise _error(403, "observatory_owner_required")

    async def owner(_=Depends(reject_service_control), user=Depends(current_user)):
        try:
            selected = native_owner_id(user)
        except ServiceIdentityError as exc:
            raise _error(exc.status_code, exc.code) from None
        if await observation_scope(db, user, write=True) != selected:
            raise _error(403, "observatory_owner_required")
        return user

    async def worker(request: Request):
        forwarded = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().casefold()
        if request.url.scheme != "https" and forwarded != "https":
            raise _error(400, "observatory_service_https_required")
        if request.query_params or request.headers.get("cookie"):
            raise _error(403, "observatory_service_authority_required")
        values = request.headers.getlist("authorization")
        return await invoke(service.authenticate, values[0] if len(values) == 1 else None,
                            capability="observatory.probe")

    @router.post("/service-identities/enroll", status_code=201)
    async def enroll(request: Request, principal=Depends(owner)):
        payload = await _json_body(request, {"descriptor", "confirmation"})
        if payload["confirmation"] != "ENROLL_OBSERVATORY_WORKER":
            raise _error(422, "observatory_service_request_invalid")
        return await invoke(service.enroll, principal, payload["descriptor"])

    @router.get("/service-identities")
    async def metadata(principal=Depends(owner)):
        return await invoke(service.list_metadata, principal)

    @router.post("/service-identities/{credential_id}/revoke")
    async def revoke(credential_id: str, request: Request, principal=Depends(owner)):
        payload = await _json_body(request, {"confirmation"})
        if payload["confirmation"] != "REVOKE_OBSERVATORY_WORKER":
            raise _error(422, "observatory_service_request_invalid")
        return await invoke(service.revoke, principal, credential_id)

    @router.get("/worker/capabilities")
    async def capabilities(principal=Depends(worker)):
        return {"authenticated": True, "capabilities": sorted(principal.capabilities),
                "policy_ref": principal.policy_ref, "config_epoch": principal.config_epoch,
                "configuration_sha256": principal.configuration_sha256, "expires_at": principal.expires_at}

    return router
