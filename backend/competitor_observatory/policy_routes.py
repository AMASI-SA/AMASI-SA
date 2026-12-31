"""Native-owner-only approval; no service credential or private execution input."""
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from .api_payload import PRIVATE_HEADERS, api_error, read_payload
from .config_store import MAX_CONFIGURATION_BYTES
from .remote_control import RemoteControl
from .service import ObservatoryError
from .service_auth import ServiceIdentityError, native_owner_id


def create_policy_router(db, current_user, *, public_origin="https://mezansalla.com"):
    origin = urlsplit(public_origin)
    if (origin.scheme != "https" or not origin.hostname or origin.username or origin.password
            or origin.path not in ("", "/") or origin.query or origin.fragment):
        raise ValueError("observatory_public_origin_invalid")
    public_origin = public_origin.rstrip("/")
    control = RemoteControl(db)
    router = APIRouter(prefix="/competitor-observatory/service-policy", tags=["competitor-observatory"])

    async def owner(request: Request):
        authorizations = [v for k, v in request.scope.get("headers", []) if k.lower() == b"authorization"]
        if len(authorizations) > 1:
            raise api_error(401, "native_owner_session_required")
        header = request.headers.get("authorization", "")
        parts = header.strip().split(None, 1)
        if len(parts) == 2 and parts[0].casefold() == "bearer" and parts[1].startswith("obsw_"):
            raise api_error(401, "native_owner_session_required")
        try:
            return native_owner_id(await current_user(request))
        except ServiceIdentityError as exc:
            raise api_error(exc.status_code, exc.code) from None

    async def invoke(method, *args, **kwargs):
        try:
            return await method(*args, **kwargs)
        except ObservatoryError as exc:
            raise api_error(exc.status_code, exc.code) from None
        except ValueError:
            raise api_error(409, "observatory_worker_policy_changed") from None
        except Exception:
            raise api_error(503, "observatory_service_unavailable") from None

    @router.get("")
    async def metadata(account=Depends(owner)):
        return JSONResponse(await invoke(control.describe, account), headers=PRIVATE_HEADERS)

    @router.put("")
    async def approve(request: Request, account=Depends(owner)):
        payload = await read_payload(request, max_bytes=MAX_CONFIGURATION_BYTES + 4096)
        if (set(payload) != {"descriptor", "expected_epoch", "confirmation"}
                or payload.get("confirmation") != "APPROVE_OBSERVATORY_POLICY"):
            raise api_error(422, "observatory_invalid_payload")
        result = await invoke(control.approve, account, payload["descriptor"],
                              expected_epoch=payload["expected_epoch"])
        return JSONResponse(result, headers=PRIVATE_HEADERS)

    @router.get("/descriptor")
    async def descriptor(account=Depends(owner)):
        result = await invoke(control.approval_descriptor, account, api_origin=public_origin)
        return JSONResponse(result, headers={**PRIVATE_HEADERS,
            "Content-Disposition": 'attachment; filename="mezan-observatory-approval.json"'})

    return router
