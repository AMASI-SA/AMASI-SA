"""Default-off, purpose-separated read edge for the fixed inventory cohort."""
import asyncio
import os

from fastapi import APIRouter, Request, Response
from starlette.responses import JSONResponse

from . import inventory_wire as wire
from .config import read_config
from .inventory_service import InventoryEvidenceError, InventorySourceService
from .metadata import MetadataUnavailable, MongoSourceMetadata, NonceReplay, SourceRateLimited
from .routes import AUTH_HEADERS, InvalidEnvelope, NO_STORE
from .service import SourceUnavailable


MAX_OPERATION_SECONDS = 35


def _headers(request):
    path = wire.SOURCE_PATH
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
                               or len(length) > len(str(wire.MAX_REQUEST_BYTES))
                               or not 0 < int(length) <= wire.MAX_REQUEST_BYTES):
        raise InvalidEnvelope
    return selected


async def _body(request, headers):
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > wire.MAX_REQUEST_BYTES:
            raise InvalidEnvelope
        data.extend(chunk)
    if not data or ("content-length" in headers and int(headers["content-length"]) != len(data)):
        raise InvalidEnvelope
    return bytes(data)


def make_erp_inventory_source_router(service, metadata):
    router = APIRouter(prefix="/internal/erp", tags=["internal-erp"])

    @router.post("/inventory-pilot13", include_in_schema=False)
    async def inventory_pilot13(request: Request):
        def failure(status, detail):
            return JSONResponse({"detail": detail}, status_code=status, headers=NO_STORE)

        try:
            async with asyncio.timeout(MAX_OPERATION_SECONDS):
                headers = _headers(request)
                raw = await asyncio.wait_for(_body(request, headers), timeout=3)
                now = service.now()
                expected = wire.verify_request(raw, headers, key_id=service.config.key_id,
                    secret=service.config.secret, expected_scope=service.config.expected_scope(), now=now)
                await metadata.admit(nonce_id=wire.nonce_claim_id(service.config.key_id, expected),
                    key_id=service.config.key_id, owner_id=service.config.owner_id, now=now)
                body = await service.read(expected)
                if type(body) is not bytes or not 0 < len(body) <= wire.MAX_RESPONSE_BYTES:
                    if type(body) is bytes and len(body) > wire.MAX_RESPONSE_BYTES:
                        raise InventoryEvidenceError(413)
                    raise SourceUnavailable("erp_inventory_unavailable")
                return Response(body, media_type="application/json", headers=NO_STORE)
        except (InvalidEnvelope, wire.InventoryProtocolError, NonceReplay):
            return failure(401, "erp_inventory_unauthorized")
        except SourceRateLimited:
            return failure(429, "erp_inventory_rate_limited")
        except InventoryEvidenceError as error:
            return failure(error.status_code, error.detail)
        except (MetadataUnavailable, SourceUnavailable):
            return failure(503, "erp_inventory_unavailable")
        except asyncio.CancelledError:
            raise
        except Exception:
            return failure(503, "erp_inventory_unavailable")

    return router


def mount_erp_inventory_source_if_enabled(api_router, db, env=None):
    """Importing/default-off mounting performs no database work or index DDL."""
    env = os.environ if env is None else env
    mode = env.get("MEZAN_ERP_INVENTORY_SOURCE_ENABLED", "0")
    if mode == "0":
        return False
    if mode != "1":
        raise ValueError("erp_inventory_configuration_invalid")
    config = read_config(env)
    if config is None:
        raise ValueError("erp_inventory_configuration_invalid")
    api_router.include_router(make_erp_inventory_source_router(
        InventorySourceService(db, config), MongoSourceMetadata(db)))
    return True
