"""Signed, independently gated exact-reference details for the CSA worker.

Customer data never enters logs or a remote model. The legacy minimal status
and buyer-discovery contracts remain independent and unchanged.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

from fastapi import APIRouter, HTTPException, Request, Response

from .service import OrderNotFoundError, get_order
from .whatsapp_order_details_live import OrderDetailsNotFound
from .whatsapp_order_details_projection import DetailsUnavailable
from .whatsapp_stage_projection import ORDER_REF
from .whatsapp_stage_service_auth import (
    ORDER_DETAILS_PATH, StageServiceUnauthorized, verify_stage_service_request,
)

VERSION = "amasi_order_details_by_number_request_v1"
MAX_JSON_BYTES = 2048
MAX_REQUEST_AGE = 60
MAX_LOCATOR_SECONDS = 0.5
FIELDS = {"schema", "order_number", "account_id", "inbox_id", "conversation_id", "message_id", "requested_at"}
NO_STORE = {"Cache-Control": "no-store"}
LOG = logging.getLogger(__name__)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_field")
        result[key] = value
    return result


def make_whatsapp_order_details_router(*, repository, fixed_owner_id, active_keys,
                                      claim_nonce, rate_limit, live_details_reader,
                                      now_fn=lambda: int(time.time())):
    if (type(fixed_owner_id) is not str or not fixed_owner_id.strip() or not active_keys
            or not callable(claim_nonce) or not callable(rate_limit)
            or not callable(live_details_reader) or not callable(now_fn)):
        raise ValueError("unconfigured_order_details_reader")
    router = APIRouter(prefix="/internal/whatsapp/order-details", tags=["internal-whatsapp"])

    @router.post("/by-number")
    async def by_number(request: Request, response: Response):
        response.headers.update(NO_STORE)

        def failure(code, detail):
            return HTTPException(status_code=code, detail=detail, headers=NO_STORE)

        try:
            body = await request.body()
            if len(body) > MAX_JSON_BYTES:
                raise ValueError("oversize")
            now = now_fn()
            stamp = request.headers.get("x-amasi-timestamp", "")
            await asyncio.to_thread(
                verify_stage_service_request, method=request.method, path=request.url.path, body=body,
                timestamp=stamp, nonce=request.headers.get("x-amasi-nonce", ""),
                key_id=request.headers.get("x-amasi-key-id", ""),
                signature=request.headers.get("x-amasi-signature", ""),
                active_keys=active_keys, claim_nonce=claim_nonce, expected_path=ORDER_DETAILS_PATH, now=now)
        except (StageServiceUnauthorized, ValueError):
            raise failure(401, "service_unauthorized") from None
        try:
            if await asyncio.to_thread(rate_limit, request.headers.get("x-amasi-key-id", "")) is not True:
                raise failure(429, "rate_limited")
        except HTTPException:
            raise
        except Exception:
            LOG.warning("whatsapp_order_details_unavailable reason=rate_limit_backend")
            raise failure(503, "details_unavailable") from None
        try:
            data = json.loads(body, object_pairs_hook=_unique,
                              parse_constant=lambda _: (_ for _ in ()).throw(ValueError("invalid_constant")))
            if (type(data) is not dict or set(data) != FIELDS or data["schema"] != VERSION
                    or type(data["order_number"]) is not str or ORDER_REF.fullmatch(data["order_number"]) is None
                    or any(type(data[key]) is not int or data[key] <= 0 for key in (
                        "account_id", "inbox_id", "conversation_id", "message_id", "requested_at"))
                    or (data["account_id"], data["inbox_id"]) != (1, 2)
                    or data["requested_at"] != int(stamp) or not 0 <= now - data["requested_at"] <= MAX_REQUEST_AGE):
                raise ValueError("invalid_context")
        except (ValueError, UnicodeError, TypeError, KeyError, RecursionError):
            raise failure(422, "invalid_order_reference") from None

        # Stored state is only a bounded locator optimization. An absent,
        # invalid or unavailable cached row never masquerades as a 404.
        dto = None
        try:
            dto = await asyncio.wait_for(get_order(repository, user_id=fixed_owner_id,
                                                    order_number=data["order_number"]),
                                         timeout=MAX_LOCATOR_SECONDS)
        except OrderNotFoundError:
            pass
        except Exception:
            LOG.info("whatsapp_order_details_locator reason=cache_unavailable")
        try:
            return await live_details_reader(dto, order_number=data["order_number"])
        except OrderDetailsNotFound:
            raise failure(404, "order_not_found") from None
        except Exception:
            LOG.warning("whatsapp_order_details_unavailable reason=source_evidence_rejected")
            raise failure(503, "details_unavailable") from None

    return router
