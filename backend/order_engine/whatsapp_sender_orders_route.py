"""Verified WhatsApp sender -> recent Mezan order statuses, READ-ONLY.

The sender's WhatsApp mobile is derived exclusively by the pinned, current
Chatwoot AgentBot on the privately controlled LightNode host. A signed
purpose-bound TLS request brings that contact to the merchant-owned Mezan
backend for a bounded exact-mobile search in the fixed tenant. Neither public
AI nor customer messages can supply or override the mobile or owner.

This module is UNMOUNTED by default. No order, payment or customer writes.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import re
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from .customer_history import normalize_saudi_mobile
from .customer_history_store import _mobile_exact_values
from whatsapp_sender_query import sender_recent_filter
from .service import get_order, OrderNotFoundError
from .whatsapp_stage_projection import stage_fact, StageNotVerified
from .whatsapp_stage_service_auth import (
    SENDER_ORDERS_PATH, verify_stage_service_request, StageServiceUnauthorized,
)

PURPOSE = "amasi.wa.sender-orders.v1"
VERSION = "amasi_chatwoot_sender_orders_proof_v1"
MOBILE = re.compile(r"9665[0-9]{8}\Z", re.ASCII)
ORDER = re.compile(r"[1-9][0-9]{5,17}\Z", re.ASCII)
PROOF = re.compile(r"[a-f0-9]{64}\Z", re.ASCII)
MAX_BODY = 2048
MAX_AGE_SECONDS = 60
MAX_DISPLAY = 3
MAX_CANDIDATES = MAX_DISPLAY + 1
RECENT_DAYS = 15
RIYADH = ZoneInfo("Asia/Riyadh")
ALLOWED = frozenset((
    "proof_version","account_id","inbox_id","conversation_id",
    "message_id","attested_at","sender_mobile","buyer_proof",
))


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_field")
        result[key] = value
    return result


def derive_sender_proof(key, *, mobile, account_id, inbox_id,
                        conversation_id, message_id, attested_at):
    if (type(key) is not bytes or len(key) < 32
            or type(mobile) is not str or MOBILE.fullmatch(mobile) is None
            or (account_id,inbox_id)!=(1,2)
            or any(type(v) is not int or v<=0 for v in
                   (conversation_id,message_id,attested_at))):
        raise ValueError("invalid_sender_proof_input")
    material = "\n".join((
        PURPOSE,"1","2",str(conversation_id),str(message_id),
        str(attested_at),mobile,
    )).encode("ascii")
    return hmac.new(key,material,hashlib.sha256).hexdigest()


class MongoSenderOrderNumbers:
    """Read ONLY bounded exact-phone candidates from the canonical V2 store.

    The final order stage must still pass fresh DTO and exact buyer matching.
    Uses no email, name or fuzzy/prefix match. Automatic phone discovery
    is limited to the last 15 days in Riyadh time. Older orders must be
    looked up using a previously shared or newly typed/screenshot order ID.
    Index inspection is a rollout gate; never do unbounded order scans.
    """
    def __init__(self, collection, *, now_fn=lambda: int(time.time())):
        if not callable(now_fn):
            raise ValueError("invalid_sender_lookup_clock")
        self._collection=collection
        self._now_fn=now_fn

    async def __call__(self, *, user_id, normalized_mobile):
        if (type(user_id) is not str or not user_id.strip()
                or type(normalized_mobile) is not str
                or MOBILE.fullmatch(normalized_mobile) is None):
            raise ValueError("invalid_sender_query")
        current=self._now_fn()
        if type(current) is not int or current<=0:
            raise ValueError("invalid_sender_lookup_clock")
        today=datetime.fromtimestamp(current,RIYADH).date()
        # Recent automatic discovery only. An explicitly supplied order ID
        # is looked up by the separate signed stage reader without this limit.
        # YYYY-MM-DD sorts before ISO timestamps on the same calendar date.
        oldest=(today-timedelta(days=RECENT_DAYS)).isoformat()
        tomorrow=(today+timedelta(days=1)).isoformat()
        exact = _mobile_exact_values(normalized_mobile)
        query = sender_recent_filter(
            user_id=user_id, exact_values=exact, oldest=oldest, tomorrow=tomorrow,
        )
        # Only the order ref is read from the candidate index query;
        # canonical fresh stages are reloaded individually afterwards.
        cursor = self._collection.find(
            query,{"_id":0,"order_number":1}
        ).sort([("order_date",-1),("order_number",-1)]).limit(MAX_CANDIDATES).max_time_ms(1500)
        found = []
        seen = set()
        async for row in cursor:
            n = row.get("order_number") if type(row) is dict else None
            if type(n) is not str or ORDER.fullmatch(n) is None:
                raise ValueError("untrustworthy_sender_candidate")
            if n not in seen:
                seen.add(n)
                found.append(n)
        return found


def make_whatsapp_sender_orders_router(
    *, repository, fixed_owner_id, active_keys, claim_nonce,
    sender_order_numbers: Callable[..., Awaitable[list[str]]],
    source_freshness: Callable[[Any], Awaitable[bool]],
    rate_limit: Callable[[str], bool] | None = None,
    now_fn: Callable[[], int] = lambda: int(time.time()),
    live_stage_reader: Callable[..., Awaitable[dict[str, Any]]] | None = None,
) -> APIRouter:
    if (type(fixed_owner_id) is not str or not fixed_owner_id.strip()
            or not active_keys or not callable(claim_nonce)
            or not callable(sender_order_numbers)
            or not callable(source_freshness)
            or (live_stage_reader is not None and not callable(live_stage_reader))):
        raise ValueError("sender_orders_not_configured")
    router=APIRouter(
        prefix="/internal/whatsapp/order-stage",tags=["internal-whatsapp"]
    )

    @router.post("/sender-orders")
    async def sender_orders(request: Request):
        def deny():
            raise HTTPException(404,"verification_required")
        try:
            body=await request.body()
            if len(body)>MAX_BODY:
                raise ValueError("oversize")
            await asyncio.to_thread(
                verify_stage_service_request,
                method=request.method,path=request.url.path,body=body,
                timestamp=request.headers.get("x-amasi-timestamp",""),
                nonce=request.headers.get("x-amasi-nonce",""),
                key_id=request.headers.get("x-amasi-key-id",""),
                signature=request.headers.get("x-amasi-signature",""),
                active_keys=active_keys,claim_nonce=claim_nonce,
                now=now_fn(),expected_path=SENDER_ORDERS_PATH,
            )
        except (StageServiceUnauthorized,ValueError):
            raise HTTPException(401,"service_unauthorized") from None
        try:
            parsed=json.loads(body,object_pairs_hook=_unique,
                parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
            if type(parsed) is not dict or set(parsed)!=ALLOWED:
                deny()
            if (parsed["proof_version"]!=VERSION
                    or (parsed["account_id"],parsed["inbox_id"])!=(1,2)
                    or any(type(parsed[name]) is not int or parsed[name]<=0
                           for name in ("account_id","inbox_id",
                           "conversation_id","message_id","attested_at"))
                    or type(parsed["sender_mobile"]) is not str
                    or MOBILE.fullmatch(parsed["sender_mobile"]) is None
                    or type(parsed["buyer_proof"]) is not str
                    or PROOF.fullmatch(parsed["buyer_proof"]) is None):
                deny()
            now=now_fn()
            if (type(now) is not int
                    or parsed["attested_at"]>now
                    or now-parsed["attested_at"]>MAX_AGE_SECONDS):
                deny()
            key=active_keys[request.headers["x-amasi-key-id"]]
            expected=derive_sender_proof(
                key,mobile=parsed["sender_mobile"],
                account_id=parsed["account_id"],inbox_id=parsed["inbox_id"],
                conversation_id=parsed["conversation_id"],
                message_id=parsed["message_id"],attested_at=parsed["attested_at"],
            )
            if not hmac.compare_digest(expected,parsed["buyer_proof"]):
                deny()
            if rate_limit is not None:
                key_id=request.headers["x-amasi-key-id"]
                # A second rate ceiling per sender, using HMAC pseudonym,
                # prevents repetitive queries without storing the phone.
                marker=hmac.new(
                    key,("sender-rate:"+parsed["sender_mobile"]).encode(),
                    hashlib.sha256,
                ).hexdigest()
                for bucket in (key_id,"sender:"+marker[:40]):
                    try:
                        if await asyncio.to_thread(rate_limit,bucket) is not True:
                            raise HTTPException(429,"rate_limited")
                    except HTTPException:
                        raise
                    except Exception:
                        raise HTTPException(503,"rate_limit_unavailable") from None
            buyer=parsed["sender_mobile"]
            # No order number is supplied by the customer in this flow.
            refs=await sender_order_numbers(
                user_id=fixed_owner_id,normalized_mobile=buyer,
            )
            if (type(refs) is not list or len(refs)>MAX_CANDIDATES
                    or any(type(r) is not str or ORDER.fullmatch(r) is None
                           for r in refs) or len(set(refs))!=len(refs)):
                raise ValueError("invalid_sender_candidates")
            async def project_one(order_number):
                dto=await get_order(
                    repository,user_id=fixed_owner_id,order_number=order_number,
                )
                # The query window is not sufficient proof if a stored
                # order_date is stale/misleading. Recheck the canonical DTO's
                # real creation time in Riyadh; an older or future order
                # must not appear in automatic discovery.
                order_created=getattr(dto,"created_at",None)
                if not isinstance(order_created,datetime) or order_created.tzinfo is None:
                    raise ValueError("unverified_order_date")
                current=datetime.fromtimestamp(now,RIYADH)
                created=order_created.astimezone(RIYADH)
                if not current-timedelta(days=RECENT_DAYS)<=created<=current:
                    return None
                # Confirm the local buyer before any fallback provider read.
                # The fresh reader independently corroborates the same buyer.
                if normalize_saudi_mobile(getattr(getattr(dto, "customer", None), "mobile", None)) != buyer:
                    raise ValueError("unverified_buyer")
                try:
                    if await source_freshness(dto) is not True:
                        raise StageNotVerified("source_not_fresh")
                    fact=stage_fact(
                        dto,order_number=order_number,verified_sender=buyer,
                        source_checked_at=now,now=now,
                    )
                except StageNotVerified:
                    if live_stage_reader is None:
                        raise
                    fact=await live_stage_reader(
                        dto, order_number=order_number, verified_sender=buyer,
                    )
                return {
                    "order_number":order_number,
                    "stage":fact["stage"],
                    "stage_description_ar":fact["stage_description_ar"],
                    "eta_verified":False,
                    "order_changes_allowed":False,
                }

            # At most MAX_CANDIDATES exact reads. Run concurrently so four
            # provider freshness checks cannot exceed the bot's request budget.
            projected = await asyncio.wait_for(
                asyncio.gather(*(project_one(ref) for ref in refs),
                               return_exceptions=True),
                timeout=5.5,
            )
            result=[]
            for item in projected:
                if isinstance(item, BaseException):
                    raise item
                if item is not None:
                    result.append(item)
            return {
                "schema":"amasi_verified_sender_orders_v1",
                "orders":result[:MAX_DISPLAY],"more_orders":len(result)>MAX_DISPLAY,
            }
        except HTTPException:
            raise
        except (ValueError,TypeError,UnicodeError,KeyError,OrderNotFoundError,StageNotVerified):
            deny()
        except Exception:
            raise HTTPException(503,"sender_orders_unavailable") from None

    return router
