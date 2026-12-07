"""Opt-in signed product-commercial advisory service (unmounted by default).

Dedicated key and fixed owner, shared atomic nonce and rate limiter required.
Only the bounded cache projection is reachable; no raw prices/costs or orders.
"""
import asyncio
from datetime import datetime, timezone
import hashlib
import json

if __package__:
    from .whatsapp_stage_service_auth import (
        PRODUCT_COMMERCIAL_PATH, KEY_ID, StageServiceUnauthorized, verify_stage_service_request,
    )
    from .whatsapp_product_commercial_cache import MAX_READ, read_product_advisory
    from .whatsapp_product_commercial_facts import ID
else:
    from whatsapp_stage_service_auth import (
        PRODUCT_COMMERCIAL_PATH, KEY_ID, StageServiceUnauthorized, verify_stage_service_request,
    )
    from whatsapp_product_commercial_cache import MAX_READ, read_product_advisory
    from whatsapp_product_commercial_facts import ID

MAX_BODY = 256
SCHEMA = "whatsapp_product_commercial_advisory_v1"


def _unique(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("duplicate_field")
        result[k] = v
    return result


def parse_request(body):
    if type(body) is not bytes or not 0 < len(body) <= MAX_BODY:
        raise ValueError("invalid_product_advisory")
    raw = json.loads(body, object_pairs_hook=_unique)
    if (type(raw) is not dict or set(raw) != {"action", "product_ids"}
            or raw["action"] != "read" or type(raw["product_ids"]) is not list
            or not 1 <= len(raw["product_ids"]) <= MAX_READ
            or any(type(x) is not str or ID.fullmatch(x) is None for x in raw["product_ids"])
            or len(set(raw["product_ids"])) != len(raw["product_ids"])):
        raise ValueError("invalid_product_advisory")
    return raw["product_ids"]


class ProductCommercialReadService:
    def __init__(self, collection, *, fixed_owner_id, active_keys, claim_nonce, rate_limit, clock):
        if (type(fixed_owner_id) is not str or not 1 <= len(fixed_owner_id) <= 200
                or type(active_keys) is not dict or not active_keys
                or any(type(k) is not str or KEY_ID.fullmatch(k) is None
                       or type(v) is not bytes or not 32 <= len(v) <= 128
                       for k, v in active_keys.items())
                or not callable(claim_nonce) or not callable(rate_limit) or not callable(clock)):
            raise ValueError("product_commercial_unconfigured")
        self.collection, self.owner, self.keys = collection, fixed_owner_id, dict(active_keys)
        self.claim_nonce, self.rate_limit, self.clock = claim_nonce, rate_limit, clock

    async def read(self, *, method, path, body, timestamp, nonce, key_id, signature):
        now = self.clock()
        if (not isinstance(now, datetime) or now.utcoffset() is None
                or type(body) is not bytes or not 0 < len(body) <= MAX_BODY):
            raise StageServiceUnauthorized("service_unauthorized")
        await asyncio.to_thread(
            verify_stage_service_request, method=method, path=path, body=body,
            timestamp=timestamp, nonce=nonce, key_id=key_id, signature=signature,
            active_keys=self.keys, claim_nonce=self.claim_nonce,
            now=int(now.timestamp()), expected_path=PRODUCT_COMMERCIAL_PATH)
        try:
            ids = parse_request(body)
            if await asyncio.to_thread(self.rate_limit, key_id) is not True:
                raise ValueError("rate_limited")
            result = await asyncio.wait_for(read_product_advisory(
                self.collection, owner_id=self.owner, product_ids=ids, now=now), timeout=1.5)
        except Exception:
            result = {"status": "unavailable", "products": []}
        return {"schema": SCHEMA, "request_digest": hashlib.sha256(body).hexdigest(),
                "as_of": now.astimezone(timezone.utc).isoformat(), **result}


def make_product_commercial_router(service):
    from fastapi import APIRouter, HTTPException, Request
    from fastapi.responses import JSONResponse
    if type(service) is not ProductCommercialReadService:
        raise ValueError("product_commercial_unconfigured")
    router = APIRouter(tags=["internal-whatsapp"])

    @router.post("/internal/whatsapp/product-commercial/read")
    async def read_product_commercial(request: Request):
        body = bytearray()
        try:
            async for chunk in request.stream():
                if len(chunk) > MAX_BODY - len(body):
                    raise StageServiceUnauthorized("service_unauthorized")
                body.extend(chunk)
            result = await service.read(
                method=request.method, path=request.url.path, body=bytes(body),
                timestamp=request.headers.get("x-amasi-timestamp", ""),
                nonce=request.headers.get("x-amasi-nonce", ""),
                key_id=request.headers.get("x-amasi-key-id", ""),
                signature=request.headers.get("x-amasi-signature", ""))
        except StageServiceUnauthorized:
            raise HTTPException(status_code=401, detail="service_unauthorized",
                                headers={"Cache-Control": "no-store"}) from None
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    return router
