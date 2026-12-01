"""Signed minimal status for an exact customer-supplied order reference.

The owner explicitly permits status-only lookup regardless of sender/buyer
matching. The pinned CSA service still checks the current bot-owned incoming
message. No caller may select another merchant or obtain private order data.
Legacy buyer-attested reads and sender discovery retain their old contracts.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Callable, Mapping
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response

from .service import get_order, OrderNotFoundError
from .whatsapp_order_number_stage_projection import number_stage_fact
from .whatsapp_stage_projection import StageNotVerified
from .whatsapp_stage_service_auth import (
    NUMBER_STAGE_PATH, StageServiceUnauthorized, verify_stage_service_request,
)

VERSION = "amasi_order_stage_by_number_request_v1"
ORDER = re.compile(r"[1-9][0-9]{5,17}\Z", re.ASCII)
MAX_JSON_BYTES = 2048
MAX_REQUEST_AGE = 60
ALLOWED_KEYS = frozenset({
    "schema", "order_number", "account_id", "inbox_id",
    "conversation_id", "message_id", "requested_at",
})
NO_STORE = {"Cache-Control": "no-store"}
LOG = logging.getLogger(__name__)


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_field")
        result[key] = value
    return result


def _invalid_constant(_):
    raise ValueError("invalid_constant")


def make_whatsapp_order_number_stage_router(
    *, repository: Any, fixed_owner_id: str,
    active_keys: Mapping[str, bytes],
    claim_nonce: Callable[[str, int], bool],
    source_freshness: Callable[[Any], Any],
    rate_limit: Callable[[str], bool],
    now_fn: Callable[[], int] = lambda: int(time.time()),
    live_stage_reader: Callable[..., Any] | None = None,
) -> APIRouter:
    if (type(fixed_owner_id) is not str or not fixed_owner_id.strip()
            or not active_keys or not callable(claim_nonce)
            or not callable(source_freshness) or not callable(rate_limit)
            or (live_stage_reader is not None and not callable(live_stage_reader))):
        raise ValueError("unconfigured_number_stage_reader")

    router = APIRouter(
        prefix="/internal/whatsapp/order-stage", tags=["internal-whatsapp"]
    )

    @router.post("/by-number")
    async def by_number(request: Request, response: Response) -> dict[str, Any]:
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
                verify_stage_service_request,
                method=request.method, path=request.url.path, body=body,
                timestamp=stamp, nonce=request.headers.get("x-amasi-nonce", ""),
                key_id=request.headers.get("x-amasi-key-id", ""),
                signature=request.headers.get("x-amasi-signature", ""),
                active_keys=active_keys, claim_nonce=claim_nonce,
                expected_path=NUMBER_STAGE_PATH, now=now,
            )
        except (StageServiceUnauthorized, ValueError):
            raise failure(401, "service_unauthorized") from None

        try:
            if await asyncio.to_thread(
                rate_limit, request.headers.get("x-amasi-key-id", "")
            ) is not True:
                raise failure(429, "rate_limited")
        except HTTPException:
            raise
        except Exception:
            LOG.warning("whatsapp_number_stage_unavailable reason=rate_limit_backend")
            raise failure(503, "status_unavailable") from None

        try:
            data = json.loads(body, object_pairs_hook=_unique_pairs,
                              parse_constant=_invalid_constant)
            if type(data) is not dict or set(data) != ALLOWED_KEYS:
                raise ValueError("unexpected_fields")
            if (data["schema"] != VERSION
                    or type(data["order_number"]) is not str
                    or ORDER.fullmatch(data["order_number"]) is None
                    or (data["account_id"], data["inbox_id"]) != (1, 2)
                    or any(type(data[k]) is not int or data[k] <= 0 for k in (
                        "account_id", "inbox_id", "conversation_id",
                        "message_id", "requested_at"))
                    or data["requested_at"] != int(stamp)
                    or data["requested_at"] > now
                    or now - data["requested_at"] > MAX_REQUEST_AGE):
                raise ValueError("invalid_context")
        except (ValueError, UnicodeError, TypeError, KeyError, RecursionError):
            raise failure(422, "invalid_order_reference") from None

        try:
            dto = await get_order(repository, user_id=fixed_owner_id,
                                  order_number=data["order_number"])
        except OrderNotFoundError as exc:
            # The canonical service also raises this error when a stored
            # provider record cannot be mapped. That is not an absent order.
            if exc.__cause__ is not None:
                LOG.warning("whatsapp_number_stage_unavailable reason=canonical_mapping_failed")
                raise failure(503, "status_unavailable") from None
            raise failure(404, "order_not_found") from None
        except Exception:
            LOG.warning("whatsapp_number_stage_unavailable reason=repository_read_failed")
            raise failure(503, "status_unavailable") from None
        try:
            try:
                if await source_freshness(dto) is not True:
                    raise StageNotVerified("status_unavailable")
                return number_stage_fact(
                    dto, order_number=data["order_number"],
                    source_checked_at=now, now=now,
                )
            except StageNotVerified:
                if live_stage_reader is None:
                    raise
                LOG.info("whatsapp_number_stage_live_check reason=cached_evidence_insufficient")
                return await live_stage_reader(dto, order_number=data["order_number"])
        except Exception:
            # Fixed codes only. Never emit an order ID, exception message,
            # customer record, secret, request body, or provider response.
            LOG.warning("whatsapp_number_stage_unavailable reason=stage_evidence_rejected")
            raise failure(503, "status_unavailable") from None

    return router
