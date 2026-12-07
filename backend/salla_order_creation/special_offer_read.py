"""Read one already owner-reviewed native offer; no gift execution authority.

Official Salla Merchant API GET /specialoffers/{id}, specialoffers.read.
Never create a campaign, modify a price, apply an offer, or infer checkout
eligibility from public wording. No arbitrary model-selected offer IDs.
"""
import asyncio
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from .readers import _scope, _resolve_salla_readers, SourceUnavailable
from .privacy_http_logs import private_http_request_logs

MAX_PRODUCTS = 100
MAX_APPROVED = 5


def _quantity(value):
    if type(value) is str and value.isascii() and value.isdigit() and len(value)<=3:
        value=int(value)
    return value if type(value) is int and 1<=value<=99 else None


def _date(value):
    if type(value) is not str or not 10<=len(value)<=40:
        return None
    try:
        result=datetime.fromisoformat(value)
        return result if result.utcoffset() is not None else result.replace(tzinfo=ZoneInfo("Asia/Riyadh"))
    except (ValueError,OverflowError):
        return None


def _ids(rows):
    if type(rows) is not list or not 1<=len(rows)<=MAX_PRODUCTS:
        return None
    if any(type(r) is not dict or type(r.get("id")) is not int or not 1<=r["id"]<10**16 for r in rows):
        return None
    ids=[r["id"] for r in rows]
    return sorted(ids) if len(set(ids))==len(ids) else None


def _full_discount(get):
    if get.get("discount_type")=="free-product":
        return True
    if get.get("discount_type")!="percentage" or type(get.get("discount_amount")) not in (str,int,float):
        return False
    try:
        amount=Decimal(str(get["discount_amount"]))
        return amount.is_finite() and amount==100
    except (InvalidOperation,ValueError):
        return False


def project_reviewed_gift(row, *, offer_id, now):
    """Extract facts only, not customer/cart entitlement or gift cost."""
    if (type(row) is not dict or type(row.get("id")) is not int or row["id"]!=offer_id
            or row.get("status")!="active" or row.get("offer_type")!="buy_x_get_y"
            or row.get("applied_to")!="product"
            or not isinstance(now,datetime) or now.utcoffset() is None):
        return None
    start,end=_date(row.get("start_date")),_date(row.get("expiry_date"))
    if start is None or end is None or not start<=now<end:
        return None
    buy,get=row.get("buy"),row.get("get")
    if (type(buy) is not dict or type(get) is not dict or buy.get("type")!="product"
            or get.get("type")!="product" or not _full_discount(get)):
        return None
    buy_ids,gift_ids=_ids(buy.get("products")),_ids(get.get("products"))
    bq,gq=_quantity(buy.get("quantity")),_quantity(get.get("quantity"))
    if buy_ids is None or gift_ids is None or bq is None or gq is None:
        return None
    return {"status":"owner_review_candidate_only","source":"native_salla_special_offer",
            "offer_id":offer_id,"buy_product_ids":buy_ids,"gift_product_ids":gift_ids,
            "buy_quantity":bq,"gift_quantity":gq,
            "source_as_of":now.astimezone(timezone.utc).isoformat(),
            "expires_at":end.astimezone(timezone.utc).isoformat(),
            "restrictions_review_required":True,"priority_and_stacking_unverified":True,
            "customer_cart_eligibility_verified":False,"gift_cost_verified":False,
            "provider_application_verified":False,"can_commit_offer":False}


async def read_reviewed_gift_offer(db, owner, offer_id, *, approved_offer_ids, now,
                                   request=None, integration_reader=None):
    """One fixed-path GET, only from a reviewed owner scope. Not chat-triggered."""
    if (type(approved_offer_ids) is not tuple or not 1<=len(approved_offer_ids)<=MAX_APPROVED
            or any(type(x) is not int or not 1<=x<10**16 for x in approved_offer_ids)
            or len(set(approved_offer_ids))!=len(approved_offer_ids)
            or type(offer_id) is not int or offer_id not in approved_offer_ids
            or not isinstance(now,datetime) or now.utcoffset() is None):
        return None
    try:
        request,integration_reader=_resolve_salla_readers(request,integration_reader)
        await asyncio.wait_for(_scope(db,owner,"specialoffers.read",integration_reader),timeout=1.5)
        with private_http_request_logs():
            response=await asyncio.wait_for(request(db,owner,"GET",f"/specialoffers/{offer_id}"),timeout=3)
        if type(response) is not dict or response.get("success") is not True:
            return None
        return project_reviewed_gift(response.get("data"),offer_id=offer_id,now=now)
    except Exception:
        return None
