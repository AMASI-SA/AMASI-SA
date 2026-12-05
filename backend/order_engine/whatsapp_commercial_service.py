"""Dedicated, optional WhatsApp commercial read boundary.

Host integration supplies a separate purpose-bound key set, shared atomic
nonce reservation, a fixed authenticated merchant binding and the derived
snapshot collection. No catalog/order/accounting recalculation is reachable.
No HTTP route is mounted by importing this module.
"""
import asyncio
from datetime import datetime, timezone

if __package__:
    from .whatsapp_stage_service_auth import (
        COMMERCIAL_PATH, StageServiceUnauthorized, verify_stage_service_request,
    )
    from .whatsapp_commercial_snapshot import (
        COUNTS, MONEY, read_latest_snapshot,
    )
else:  # Standalone offline regression tests, without importing the app.
    from whatsapp_stage_service_auth import (
        COMMERCIAL_PATH, StageServiceUnauthorized, verify_stage_service_request,
    )
    from whatsapp_commercial_snapshot import COUNTS, MONEY, read_latest_snapshot

BODY = b'{"action":"latest"}'
MAX_ROW_COUNT = 32
TOP_FIELDS = (
    "schema", "day", "source_revision", "source_as_of", "currency", "basis",
    "internal_only", "status", "product_costs_complete", "ads_source_as_of",
    "profit_before_operating_sar", "profit_before_ads_and_operating_sar",
    "shipping_breakdown_reconciled", "payment_breakdown_reconciled",
    "snapshot_age_seconds", "snapshot_freshness", "ads_age_seconds",
    "ads_freshness", "profit_quality", "profit_before_ads_quality",
    "profit_basis", "known_ads_subtotal_sar",
)
ROW_FIELDS = ("key", "orders_count", "reported_cost_sar", "observed_cost_per_order_sar")
CAVEATS = frozenset((
    "product_costs_incomplete", "advertising_freshness_unknown",
    "advertising_freshness_delayed", "snapshot_delayed",
    "shipping_breakdown_unreconciled", "payment_breakdown_unreconciled",
    "dashboard_net_profit_unavailable", "advertising_amount_incomplete",
    "recorded_components_incomplete", "sales_currency_incomplete",
    "financial_cohort_incomplete", "payment_fees_incomplete",
))


class CommercialReadUnavailable(ValueError):
    pass


def _wire(value):
    """Exclude all unrelated cache fields; only the defined aggregate contract."""
    output = {key: value.get(key) for key in TOP_FIELDS}
    for key, fields in (("counts", COUNTS), ("totals_sar", MONEY)):
        row = value.get(key)
        if type(row) is not dict:
            raise CommercialReadUnavailable("commercial_summary_unavailable")
        output[key] = {field: row.get(field) for field in fields}
    for field in ("shipping", "payments"):
        rows = value.get(field)
        if type(rows) is not list or len(rows) > MAX_ROW_COUNT or any(type(row) is not dict for row in rows):
            raise CommercialReadUnavailable("commercial_summary_unavailable")
        output[field] = [{key: row.get(key) for key in ROW_FIELDS} for row in rows]
    output["caveats"] = [x for x in value.get("caveats", [])
                         if type(x) is str and x in CAVEATS]
    return output


class CommercialReadService:
    """Only a fixed merchant, one cache lookup, a separate signed read scope."""

    def __init__(self, collection, *, fixed_owner_id, active_keys, claim_nonce, clock, rate_limit=None):
        if (type(fixed_owner_id) is not str or not 1 <= len(fixed_owner_id) <= 200
                or type(active_keys) is not dict or not active_keys
                or any(type(key) is not str or type(secret) is not bytes or len(secret) < 32
                       for key, secret in active_keys.items())
                or not callable(claim_nonce) or not callable(clock)
                or (rate_limit is not None and not callable(rate_limit))):
            raise ValueError("commercial_service_unconfigured")
        self.collection = collection
        self.owner = fixed_owner_id
        self.keys = dict(active_keys)
        self.claim_nonce = claim_nonce
        self.clock = clock
        self.rate_limit = rate_limit

    async def read(self, *, method, path, body, timestamp, nonce, key_id, signature):
        now = self.clock()
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise CommercialReadUnavailable("commercial_summary_unavailable")
        if body != BODY:
            raise StageServiceUnauthorized("service_unauthorized")
        await asyncio.to_thread(
            verify_stage_service_request, method=method, path=path, body=body,
            timestamp=timestamp, nonce=nonce, key_id=key_id, signature=signature,
            active_keys=self.keys, claim_nonce=self.claim_nonce,
            now=int(now.timestamp()), expected_path=COMMERCIAL_PATH,
        )
        try:
            if self.rate_limit is not None:
                allowed = await asyncio.to_thread(self.rate_limit, key_id)
                if allowed is not True:
                    raise CommercialReadUnavailable("commercial_summary_unavailable")
            result = await asyncio.wait_for(
                read_latest_snapshot(self.collection, owner_id=self.owner, now=now),
                timeout=1.5,
            )
            if result is None:
                return {"status": "unavailable"}
            return _wire(result)
        except Exception:
            raise CommercialReadUnavailable("commercial_summary_unavailable") from None


def make_commercial_router(service):
    """Opt-in route factory; the deployment must explicitly mount it."""
    from fastapi import APIRouter, HTTPException, Request
    from fastapi.responses import JSONResponse

    if type(service) is not CommercialReadService:
        raise ValueError("commercial_service_unconfigured")
    router = APIRouter(tags=["internal-whatsapp"])

    @router.post("/internal/whatsapp/commercial-summary/read")
    async def read_summary(request: Request):
        body = bytearray()
        try:
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > len(BODY):
                    raise StageServiceUnauthorized("service_unauthorized")
            result = await service.read(
                method=request.method, path=request.url.path, body=bytes(body),
                timestamp=request.headers.get("x-amasi-timestamp", ""),
                nonce=request.headers.get("x-amasi-nonce", ""),
                key_id=request.headers.get("x-amasi-key-id", ""),
                signature=request.headers.get("x-amasi-signature", ""),
            )
        except StageServiceUnauthorized:
            raise HTTPException(status_code=401, detail="service_unauthorized",
                                headers={"Cache-Control": "no-store"}) from None
        except CommercialReadUnavailable:
            raise HTTPException(status_code=503, detail="commercial_summary_unavailable",
                                headers={"Cache-Control": "no-store"}) from None
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    return router
