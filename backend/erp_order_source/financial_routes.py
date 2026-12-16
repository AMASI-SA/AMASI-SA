"""Default-off, purpose-separated authenticated accounting source routes."""
import asyncio
import os

from fastapi import APIRouter, Request, Response
from starlette.responses import JSONResponse

from . import financial_wire, financial_order_wire
from .config import read_config
from .financial_service import FinancialSourceService
from .metadata import MongoSourceMetadata, MetadataUnavailable, NonceReplay, SourceRateLimited
from .routes import AUTH_HEADERS, NO_STORE, InvalidEnvelope
from .service import SourceUnavailable


def _headers(request, protocol):
    path = protocol.SOURCE_PATH
    if (request.method != "POST" or request.url.path != path
            or request.scope.get("raw_path", path.encode()) != path.encode()
            or request.scope.get("query_string", b"")):
        raise InvalidEnvelope
    selected = {}
    for name, value in request.scope.get("headers", []):
        try:
            key, val = name.decode("ascii").lower(), value.decode("ascii")
        except (ValueError, UnicodeError):
            raise InvalidEnvelope from None
        if key in {"cookie", "authorization"}:
            raise InvalidEnvelope
        if key in AUTH_HEADERS or key in {"content-type", "content-length", "content-encoding"}:
            if key in selected:
                raise InvalidEnvelope
            selected[key] = val
    if (not AUTH_HEADERS <= set(selected)
            or selected.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json"
            or selected.get("content-encoding", "identity") != "identity"):
        raise InvalidEnvelope
    length = selected.get("content-length")
    if length is not None and (not length.isascii() or not length.isdecimal()
                               or not 0 < int(length) <= protocol.MAX_REQUEST_BYTES):
        raise InvalidEnvelope
    return selected


async def _body(request, headers, protocol):
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > protocol.MAX_REQUEST_BYTES:
            raise InvalidEnvelope
    if not data or ("content-length" in headers and int(headers["content-length"]) != len(data)):
        raise InvalidEnvelope
    return bytes(data)


def make_financial_source_router(service, metadata, order_service=None):
    router = APIRouter(prefix="/internal/erp", tags=["internal-erp"])

    async def handle(request, selected_service, protocol, seconds):
        def failure(code, detail):
            return JSONResponse({"detail": detail}, status_code=code, headers=NO_STORE)
        try:
            async with asyncio.timeout(seconds):
                headers = _headers(request, protocol)
                raw = await asyncio.wait_for(_body(request, headers, protocol), timeout=3)
                now = selected_service.now()
                expected = protocol.verify_request(raw, headers, key_id=selected_service.config.key_id,
                    secret=selected_service.config.secret, expected_scope=selected_service.config.expected_scope(), now=now)
                await metadata.admit(nonce_id=protocol.nonce_claim_id(selected_service.config.key_id, expected),
                    key_id=selected_service.config.key_id, owner_id=selected_service.config.owner_id, now=now)
                body = await selected_service.read(expected)
                return Response(body, media_type="application/json", headers=NO_STORE)
        except (InvalidEnvelope, financial_wire.FinancialProtocolError, NonceReplay):
            return failure(401, "erp_financial_unauthorized")
        except SourceRateLimited:
            return failure(429, "erp_financial_rate_limited")
        except (MetadataUnavailable, SourceUnavailable):
            return failure(503, "erp_financial_unavailable")
        except asyncio.CancelledError:
            raise
        except BaseException:
            return failure(503, "erp_financial_unavailable")

    @router.post("/financial-events", include_in_schema=False)
    async def events(request: Request):
        return await handle(request, service, financial_wire, 15)

    if order_service is not None:
        @router.post("/financial-order", include_in_schema=False)
        async def order(request: Request):
            return await handle(request, order_service, financial_order_wire, 40)
    return router


def mount_erp_financial_source_if_enabled(api_router, db, env=None):
    env = os.environ if env is None else env
    mode = env.get("MEZAN_ERP_FINANCIAL_SOURCE_ENABLED", "0")
    if mode == "0":
        return False
    if mode != "1" or env.get("MEZAN_ERP_FINANCIAL_WINDOW_INDEX_READY", "0") not in {"0", "1"}:
        raise ValueError("erp_financial_configuration_invalid")
    config = read_config(env)
    if config is None:
        raise ValueError("erp_financial_configuration_invalid")
    from .financial_order_service import FinancialOrderSourceService
    events = FinancialSourceService(db, config,
        window_index_ready=env.get("MEZAN_ERP_FINANCIAL_WINDOW_INDEX_READY", "0") == "1")
    api_router.include_router(make_financial_source_router(events, MongoSourceMetadata(db),
                                                          FinancialOrderSourceService(db, config)))
    return True
