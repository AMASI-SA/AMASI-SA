"""Default-off signed ingest and authenticated owner UI adapters.

The internal caller can only record acknowledged, non-PII handoffs. It cannot
select a manual quote, link an order, certify money or create an order.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import os
import re

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from . import manual_handoff as handoffs
from .manual_handoff_contract import HandoffDenied, MAX_BODY, PATH, linked_native_cart_matches
from .manual_draft import _owner, _fail, _HEADERS
from order_engine.whatsapp_stage_service_auth import StageServiceUnauthorized, verify_stage_service_request

PREFIX = "AMASI_WHATSAPP_SALES_HANDOFF_"


def configuration():
    flag = os.environ.get(PREFIX + "ENABLED", "0")
    if flag not in ("0", "1"):
        raise RuntimeError("invalid_sales_handoff_configuration")
    if flag == "0":
        return None
    owner = os.environ.get(PREFIX + "OWNER_ID", "")
    key_id = os.environ.get(PREFIX + "KEY_ID", "")
    try:
        secret = bytes.fromhex(os.environ.get(PREFIX + "KEY_HEX", ""))
    except ValueError:
        raise RuntimeError("invalid_sales_handoff_configuration") from None
    if (not 1 <= len(owner) <= 200 or not 32 <= len(secret) <= 128
            or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key_id) is None
            or owner != os.environ.get("MEZAN_ASSISTED_SALLA_OWNER_ID", "")):
        raise RuntimeError("invalid_sales_handoff_configuration")
    for scope in ("STAGE", "COMMERCIAL", "OFFER_ECONOMICS", "PRODUCT_COMMERCIAL", "OUTCOME"):
        prefix = "AMASI_WHATSAPP_" + scope + "_"
        other_key, other_id = os.environ.get(prefix + "KEY_HEX", ""), os.environ.get(prefix + "KEY_ID", "")
        try:
            reused = bool(other_key) and bytes.fromhex(other_key) == secret
        except ValueError:
            raise RuntimeError("invalid_sales_handoff_configuration") from None
        if reused or other_id and other_id == key_id:
            raise RuntimeError("distinct_sales_handoff_key_required")
        other_owner = os.environ.get(prefix + "OWNER_ID", "")
        if other_owner and other_owner != owner:
            raise RuntimeError("sales_handoff_owner_mismatch")
    return {"owner": owner, "key_id": key_id, "secret": secret}


async def fresh_owner(db, owner):
    try:
        user = await asyncio.wait_for(db.users.find_one({"id": owner}), timeout=2)
        return _owner(user) == owner
    except Exception:
        return False


def require_configuration(owner):
    settings = configuration()
    if settings is None:
        raise _fail(503, "sales_handoff_disabled")
    if owner != settings["owner"]:
        raise _fail(403, "sales_handoff_owner_required")
    return settings


class SalesHandoffRecordService:
    def __init__(self, db, *, fixed_owner_id, active_keys, claim_nonce, rate_limit, clock=None):
        if (type(fixed_owner_id) is not str or not 1 <= len(fixed_owner_id) <= 200
                or type(active_keys) is not dict or not active_keys
                or any(type(k) is not str or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", k) is None
                       or type(v) is not bytes or not 32 <= len(v) <= 128 for k, v in active_keys.items())
                or not callable(claim_nonce) or not callable(rate_limit)):
            raise ValueError("sales_handoff_unconfigured")
        self.db, self.owner, self.keys = db, fixed_owner_id, dict(active_keys)
        self.claim_nonce, self.rate_limit = claim_nonce, rate_limit
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    async def record(self, *, method, path, body, timestamp, nonce, key_id, signature):
        now = self.clock()
        await asyncio.to_thread(verify_stage_service_request, method=method, path=path, body=body,
            timestamp=timestamp, nonce=nonce, key_id=key_id, signature=signature, active_keys=self.keys,
            claim_nonce=self.claim_nonce, now=int(now.timestamp()), expected_path=PATH)
        if await asyncio.to_thread(self.rate_limit, key_id) is not True:
            raise HandoffDenied("sales_handoff_rate_limited", 429)
        return await asyncio.wait_for(handoffs.record_handoff(self.db, owner=self.owner, body=body, now=now), timeout=5)


def make_internal_router(service):
    router = APIRouter(tags=["internal-whatsapp"])

    @router.post("/internal/whatsapp/sales-handoffs/record")
    async def record(request: Request):
        body = bytearray()
        try:
            if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json" or request.url.query:
                raise StageServiceUnauthorized()
            async for chunk in request.stream():
                if len(body) + len(chunk) > MAX_BODY:
                    raise StageServiceUnauthorized()
                body.extend(chunk)
            result = await service.record(method=request.method, path=request.url.path, body=bytes(body),
                timestamp=request.headers.get("x-amasi-timestamp", ""), nonce=request.headers.get("x-amasi-nonce", ""),
                key_id=request.headers.get("x-amasi-key-id", ""), signature=request.headers.get("x-amasi-signature", ""))
        except StageServiceUnauthorized:
            raise _fail(401, "service_unauthorized") from None
        except HandoffDenied as exc:
            raise _fail(exc.status, exc.code) from None
        except Exception:
            raise _fail(503, "sales_handoff_storage_unavailable") from None
        return JSONResponse(result, headers=_HEADERS)

    return router


def mount_internal_if_enabled(api_router, db):
    settings = configuration()
    if settings is None:
        return False
    from pymongo import MongoClient
    from order_engine.whatsapp_stage_mount import MongoNonceClaim, MongoAssistantRateLimit
    mongo_url, db_name = os.environ.get("MONGO_URL"), os.environ.get("DB_NAME")
    if not mongo_url or not db_name:
        raise RuntimeError("missing_sales_handoff_storage")
    # Index creation belongs to explicit startup opt-in; HTTP never migrates.
    with MongoClient(mongo_url, serverSelectionTimeoutMS=1500, socketTimeoutMS=1500) as client:
        for name, specs in handoffs.INDEXES.items():
            for index_name, keys, options in specs:
                client[db_name][name].create_index(keys, name=index_name, **options)
    service = SalesHandoffRecordService(db, fixed_owner_id=settings["owner"], active_keys={settings["key_id"]: settings["secret"]},
        claim_nonce=MongoNonceClaim(mongo_url, db_name), rate_limit=MongoAssistantRateLimit(mongo_url, db_name))
    api_router.include_router(make_internal_router(service))
    return True


async def _result(operation):
    try:
        return JSONResponse(await operation, headers=_HEADERS)
    except HandoffDenied as exc:
        raise _fail(exc.status, exc.code) from None
    except Exception as exc:
        from order_engine.whatsapp_financial_outcome_sources import EvidenceUnavailable
        if isinstance(exc, EvidenceUnavailable):
            code = str(exc)
            statuses = {"outcome_evidence_changed_review_again": 409, "outcome_evidence_incomplete": 409,
                        "outcome_linked_cart_changed": 409, "outcome_binding_expired": 409,
                        "outcome_review_not_authorized": 403, "outcome_binding_invalid": 400,
                        "outcome_strategy_invalid": 400}
            if code in statuses:
                raise _fail(statuses[code], code) from None
        raise _fail(503, "sales_handoff_verification_unavailable") from None


def mount_owner_routes(router, db, current_user):
    from .manual_owner_order import _request_json
    base = "/manual-draft"

    def context(user):
        owner = _owner(user)
        settings = require_configuration(owner)
        return owner, settings, lambda: fresh_owner(db, owner)

    @router.get(base + "/handoffs/capability")
    async def capability(user: dict = Depends(current_user)):
        owner = _owner(user)
        settings = configuration()
        return JSONResponse({"sales_handoff_enabled": bool(settings and settings["owner"] == owner)}, headers=_HEADERS)

    @router.get(base + "/handoffs")
    async def pending(prefix: str = "", user: dict = Depends(current_user)):
        owner, _, authorize = context(user)
        return await _result(handoffs.list_handoffs(db, owner=owner, authorize=authorize, prefix=prefix))

    @router.post(base + "/handoffs/{handoff_ref}/select")
    async def select(handoff_ref: str, request: Request, user: dict = Depends(current_user)):
        owner, _, authorize = context(user)
        data = await _request_json(request)
        if set(data) != {"intent_id", "quote_ref", "quote_digest", "quote_version", "source_summary_reviewed", "private_options_reviewed"}:
            raise _fail(400, "sales_handoff_review_required")
        return await _result(handoffs.select_handoff(db, owner=owner, handoff_ref=handoff_ref, authorize=authorize, **data))

    @router.get(base + "/intent/{intent_id}/handoff")
    async def status(intent_id: str, user: dict = Depends(current_user)):
        owner, _, authorize = context(user)
        return await _result(handoffs.selection_status(db, owner=owner, intent_id=intent_id, authorize=authorize))

    @router.post(base + "/intent/{intent_id}/handoff/link")
    async def link(intent_id: str, request: Request, user: dict = Depends(current_user)):
        owner, settings, authorize = context(user)
        if await _request_json(request) != {}:
            raise _fail(400, "invalid_sales_handoff_link")
        return await _result(handoffs.link_selected_order(db, owner=owner, intent_id=intent_id, secret=settings["secret"], authorize=authorize))

    @router.post(base + "/intent/{intent_id}/handoff/release")
    async def release(intent_id: str, request: Request, user: dict = Depends(current_user)):
        owner, _, authorize = context(user)
        data = await _request_json(request)
        if set(data) != {"release_unsubmitted_selection"} or data["release_unsubmitted_selection"] is not True:
            raise _fail(400, "sales_handoff_release_confirmation_required")
        return await _result(handoffs.release_unsubmitted_selection(db, owner=owner, intent_id=intent_id, authorize=authorize))

    async def financial_context(user, handoff_ref):
        owner, settings, authorize = context(user)
        row = await handoffs.verified_link(db, owner=owner, handoff_ref=handoff_ref, authorize=authorize)
        try:
            secret = bytes.fromhex(os.environ.get("AMASI_WHATSAPP_OUTCOME_KEY_HEX", ""))
        except ValueError:
            secret = b""
        if (not 32 <= len(secret) <= 128 or secret == settings["secret"]
                or os.environ.get("AMASI_WHATSAPP_OUTCOME_OWNER_ID", "") != owner):
            raise HandoffDenied("sales_outcome_unconfigured", 503)
        return {"owner": owner, "order_id": row["order_id"], "order_number": row["order_number"],
                "binding_ref": row["_id"], "retention_until": handoffs._utc(row["expires_at"]), "secret": secret, "authorize": authorize,
                "strategy": {"regular_candidate": "regular_price", "coupon_candidate": "coupon",
                             "shipping_candidate": "shipping_concession", "mixed_candidate": "mixed"}.get(row.get("strategy"), "unknown"),
                "validate_order": lambda order: linked_native_cart_matches(order, row, secret=settings["secret"], owner=owner)}

    @router.get(base + "/handoffs/{handoff_ref}/outcome")
    async def outcome(handoff_ref: str, user: dict = Depends(current_user)):
        async def read():
            from order_engine.whatsapp_financial_outcome import read_financial_outcome
            fields = await financial_context(user, handoff_ref)
            authorize = fields.pop("authorize")
            if await authorize() is not True:
                raise HandoffDenied("sales_handoff_owner_required", 403)
            result = await read_financial_outcome(db, **fields)
            if await authorize() is not True:
                raise HandoffDenied("sales_handoff_owner_required", 403)
            return result
        return await _result(read())

    @router.post(base + "/handoffs/{handoff_ref}/outcome/certify")
    async def certify(handoff_ref: str, request: Request, user: dict = Depends(current_user)):
        data = await _request_json(request)
        if set(data) != {"evidence_digest", "finality_confirmed", "costs_complete_confirmed"}:
            raise _fail(400, "sales_outcome_review_required")
        async def approve():
            from order_engine.whatsapp_financial_outcome import certify_financial_outcome
            fields = await financial_context(user, handoff_ref)
            return await certify_financial_outcome(db, actor_id=fields["owner"], **fields, **data)
        return await _result(approve())
