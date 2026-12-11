"""Unmounted, default-disabled dedicated ERP period-inventory endpoint."""
import asyncio
import os

from fastapi import APIRouter, Request, Response
from starlette.responses import JSONResponse

from . import period_wire as wire
from .config import read_config
from .metadata import MetadataUnavailable, MongoSourceMetadata, NonceReplay, SourceRateLimited
from .period_service import PeriodSourceService
from .routes import InvalidEnvelope, NO_STORE, _body
from .service import SourceUnavailable


MAX_OPERATION_SECONDS = 120


def _headers(request):
    if (request.method != "POST" or request.url.path != wire.SOURCE_PATH
            or request.scope.get("raw_path", wire.SOURCE_PATH.encode()) != wire.SOURCE_PATH.encode()
            or request.scope.get("query_string", b"")):
        raise InvalidEnvelope
    selected = {}
    names = set(wire.HEADER_NAMES) | {"content-type", "content-length", "content-encoding"}
    for name, value in request.scope.get("headers", []):
        try:
            key, value = name.decode("ascii").lower(), value.decode("ascii")
        except (ValueError, UnicodeError):
            raise InvalidEnvelope from None
        if key in {"cookie", "authorization"}:
            raise InvalidEnvelope
        if key in names:
            if key in selected:
                raise InvalidEnvelope
            selected[key] = value
    if (not set(wire.HEADER_NAMES) <= set(selected)
            or selected.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json"
            or selected.get("content-encoding", "identity") != "identity"):
        raise InvalidEnvelope
    length = selected.get("content-length")
    if length is not None and (not length.isascii() or not length.isdecimal()
                               or not 0 < int(length) <= wire.MAX_REQUEST_BYTES):
        raise InvalidEnvelope
    return selected


def make_erp_order_period_router(service, metadata):
    router = APIRouter(prefix="/internal/erp", tags=["internal-erp"])

    @router.post("/order-period", include_in_schema=False)
    async def order_period(request: Request):
        def failure(status, detail):
            return JSONResponse({"detail": detail}, status_code=status, headers=NO_STORE)

        try:
            async with asyncio.timeout(MAX_OPERATION_SECONDS):
                headers = _headers(request)
                body = await asyncio.wait_for(_body(request, headers), timeout=3)
                now = service.now()
                expected = wire.verify_request(body, headers, key_id=service.config.key_id,
                    secret=service.config.secret, expected_scope=service.config.expected_scope(), now=now)
                await metadata.admit(nonce_id=wire.nonce_claim_id(service.config.key_id, expected),
                                     key_id=service.config.key_id, owner_id=service.config.owner_id, now=now)
                raw = await service.read(expected)
                return Response(raw, media_type="application/json", headers=NO_STORE)
        except (InvalidEnvelope, wire.PeriodProtocolError, NonceReplay):
            return failure(401, "erp_period_unauthorized")
        except SourceRateLimited:
            return failure(429, "erp_period_rate_limited")
        except (MetadataUnavailable, SourceUnavailable):
            return failure(503, "erp_period_unavailable")
        except asyncio.CancelledError:
            raise
        except BaseException:
            return failure(503, "erp_period_unavailable")

    return router


def mount_erp_order_period_if_enabled(api_router, db, env=None):
    """An explicit future server hook is required; importing performs no I/O."""
    env = os.environ if env is None else env
    mode = env.get("MEZAN_ERP_PERIOD_SOURCE_ENABLED", "0")
    if mode == "0":
        return False
    if mode != "1":
        raise ValueError("erp_period_configuration_invalid")
    config = read_config(env)
    if config is None:
        raise ValueError("erp_period_configuration_invalid")
    api_router.include_router(make_erp_order_period_router(PeriodSourceService(db, config),
                                                         MongoSourceMetadata(db)))
    return True
