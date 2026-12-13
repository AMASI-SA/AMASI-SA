"""Dedicated ERP-only authenticated source response; raw data stays off logs."""
import asyncio

from fastapi import APIRouter, Request, Response
from starlette.responses import JSONResponse

from .metadata import MetadataUnavailable, NonceReplay, SourceRateLimited
from .service import SourceUnavailable
from .vendor.order_source_request_auth import (
    AuthError, MAX_REQUEST_BYTES, SOURCE_PATH, nonce_claim_id, verify_request,
)


NO_STORE = {"Cache-Control": "no-store, private", "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff"}
AUTH_HEADERS = frozenset(("x-mezan-erp-key-id", "x-mezan-erp-timestamp",
                          "x-mezan-erp-nonce", "x-mezan-erp-signature"))
MAX_OPERATION_SECONDS = 35


class InvalidEnvelope(ValueError):
    pass


def _headers(request):
    if (request.method != "POST" or request.url.path != SOURCE_PATH
            or request.scope.get("raw_path", SOURCE_PATH.encode()) != SOURCE_PATH.encode()
            or request.scope.get("query_string", b"")):
        raise InvalidEnvelope
    selected = {}
    for name, value in request.scope.get("headers", []):
        try:
            key = name.decode("ascii").lower()
            val = value.decode("ascii")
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
                               or not 0 < int(length) <= MAX_REQUEST_BYTES):
        raise InvalidEnvelope
    return selected


async def _body(request, headers):
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > MAX_REQUEST_BYTES:
            raise InvalidEnvelope
    if not data or ("content-length" in headers and int(headers["content-length"]) != len(data)):
        raise InvalidEnvelope
    return bytes(data)


def make_erp_order_source_router(service, metadata):
    router = APIRouter(prefix="/internal/erp", tags=["internal-erp"])

    @router.post("/original-order", include_in_schema=False)
    async def original_order(request: Request):
        def failure(code, detail, *, diagnostic=None, stage=None, field=None):
            response_headers = dict(NO_STORE)
            # This diagnostic is restricted to a successfully HMAC-verified
            # caller. Never return provider exception text or business data.
            if authenticated and diagnostic is not None:
                response_headers["X-Mezan-Erp-Source-Diagnostic"] = diagnostic
                if stage is not None:
                    response_headers["X-Mezan-Erp-Observation-Stage"] = stage
                    if field is not None:
                        response_headers["X-Mezan-Erp-Observation-Field"] = field
            return JSONResponse({"detail": detail}, status_code=code, headers=response_headers)

        authenticated = False
        try:
            async with asyncio.timeout(MAX_OPERATION_SECONDS):
                headers = _headers(request)
                body = await asyncio.wait_for(_body(request, headers), timeout=5)
                now = service.now()
                expected = verify_request(body, headers, key_id=service.config.key_id,
                    secret=service.config.secret, expected_scope=service.config.expected_scope(), now=now)
                authenticated = True
                await metadata.admit(nonce_id=nonce_claim_id(service.config.key_id, expected),
                                     key_id=service.config.key_id, owner_id=service.config.owner_id, now=now)
                raw = await service.read(expected)
                return Response(raw, media_type="application/json", headers=NO_STORE)
        except (InvalidEnvelope, AuthError, NonceReplay):
            return failure(401, "erp_source_unauthorized")
        except SourceRateLimited:
            return failure(429, "erp_source_rate_limited")
        except MetadataUnavailable:
            return failure(503, "erp_source_unavailable")
        except SourceUnavailable as error:
            return failure(503, "erp_source_unavailable", diagnostic=error.diagnostic, stage=error.stage, field=error.field)
        except asyncio.CancelledError:
            raise
        except BaseException:
            # Providers, Mongo and decryption can produce private diagnostics.
            # None is included in a response, log record or exception chain.
            return failure(503, "erp_source_unavailable")

    return router
