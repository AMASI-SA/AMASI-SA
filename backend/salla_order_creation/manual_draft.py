"""Owner-only manual order draft reads. No quote or order writer is mounted here."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, Query, Request, Response

from .catalog_validation import CartUnverified, validate_catalog_products
from .http_limits import BodyTooLarge, read_bounded_action_body
from .order_options import OrderOptionsDenied, resolve_private_destination
from .payload import Product
from .readers import (
    SourceUnavailable, read_checkout_payment_methods, read_exact_product,
    read_shipping_rate_candidates,
)

_HEADERS = {"Cache-Control": "no-store"}
_MAX_ID = 9007199254740991
_COUNTRIES = frozenset({"SA", "AE", "KW", "QA", "BH", "OM"})
_TIMEOUT = 18


def _fail(status, code):
    return HTTPException(status_code=status, detail={"code": code}, headers=_HEADERS)


def _owner(user):
    from auth import account_is_disabled

    if (not isinstance(user, dict) or user.get("role") != "owner"
            or not str(user.get("id") or "").strip() or account_is_disabled(user)):
        raise _fail(403, "owner_only")
    return str(user["id"])


async def _body(request):
    try:
        raw = await read_bounded_action_body(request)
        data = json.loads(raw)
    except (BodyTooLarge, ValueError, UnicodeError):
        raise _fail(400, "invalid_manual_draft") from None
    if not isinstance(data, dict):
        raise _fail(400, "invalid_manual_draft")
    return data


async def _source(awaitable):
    try:
        return await asyncio.wait_for(awaitable, timeout=_TIMEOUT)
    except asyncio.TimeoutError:
        raise _fail(504, "manual_source_timeout") from None
    except (SourceUnavailable, OrderOptionsDenied):
        raise _fail(409, "manual_source_unavailable") from None
    except CartUnverified:
        raise _fail(409, "manual_cart_unverified") from None
    except Exception:
        raise _fail(503, "manual_source_unavailable") from None


def _products(data):
    rows = data.get("products")
    if set(data) != {"products"} or not isinstance(rows, list) or not 1 <= len(rows) <= 10:
        raise _fail(400, "invalid_manual_cart")
    products = []
    try:
        for row in rows:
            if (not isinstance(row, dict)
                    or row.get("identifier_type") != "id"
                    or type(row.get("identifier")) is not int
                    or not 0 < row["identifier"] <= _MAX_ID
                    or type(row.get("quantity")) is not int):
                raise ValueError("invalid identity")
            products.append(Product.model_validate(row))
    except (ValueError, TypeError):
        # Pydantic errors can contain raw personalization; never expose them.
        raise _fail(400, "invalid_manual_cart") from None
    return products


def mount_manual_draft_routes(router, db, current_user):
    @router.get("/manual-draft/product")
    async def product(response: Response, product_id: int = Query(ge=1, le=_MAX_ID),
                      user: dict = Depends(current_user)):
        owner_id = _owner(user)
        result = await _source(read_exact_product(db, owner_id, product_id))
        response.headers.update(_HEADERS)
        return result

    @router.post("/manual-draft/destination")
    async def destination(request: Request, response: Response,
                          user: dict = Depends(current_user)):
        owner_id = _owner(user)
        data = await _body(request)
        country, city = data.get("country_code"), data.get("city_name")
        if (set(data) != {"country_code", "city_name"}
                or type(country) is not str or country not in _COUNTRIES
                or type(city) is not str or not 1 <= len(city.strip()) <= 100):
            raise _fail(400, "invalid_manual_destination")
        facts = await _source(resolve_private_destination(
            db, owner_id, country_code=country, city_name=city.strip(),
        ))
        response.headers.update(_HEADERS)
        return {"destination": facts, "destination_verified": True,
                "full_address_verified": False, "order_created": False}

    @router.post("/manual-draft/checkout-options")
    async def checkout_options(request: Request, response: Response,
                               user: dict = Depends(current_user)):
        owner_id = _owner(user)
        data = await _body(request)
        country, city = data.get("country_code"), data.get("city_name")
        postal = data.get("postal_code")
        if (set(data) != {"country_code", "city_name", "postal_code"}
                or type(country) is not str or country not in _COUNTRIES
                or type(city) is not str or not 1 <= len(city.strip()) <= 100
                or (postal is not None and (type(postal) is not str
                    or not 1 <= len(postal) <= 20 or not postal.isalnum()))):
            raise _fail(400, "invalid_manual_destination")

        async def inspect():
            facts = await resolve_private_destination(
                db, owner_id, country_code=country, city_name=city.strip(),
            )
            rates, methods = [], []
            shipping_status, payment_status = "source_unavailable", "source_unavailable"
            try:
                rates = await read_shipping_rate_candidates(
                    db, owner_id, country_id=facts["country_id"], city_id=facts["city_id"],
                    postal_code=postal,
                )
                shipping_status = "estimate_only" if rates else "no_rates"
            except SourceUnavailable:
                pass
            try:
                payment = await read_checkout_payment_methods(db, owner_id)
                methods = [method for method in ("mada", "credit_card")
                           if method in payment["eligible_create_order_method_candidates"]]
                payment_status = "candidate_only" if methods else "no_methods"
            except SourceUnavailable:
                pass
            return {"destination": facts, "shipping_rates": rates,
                    "shipping_status": shipping_status, "payment_methods": methods,
                    "payment_status": payment_status, "is_final_cart_quote": False,
                    "carrier_payment_eligibility_verified": False, "can_create_order": False}

        result = await _source(inspect())
        response.headers.update(_HEADERS)
        return result

    @router.post("/manual-draft/cart-check")
    async def cart_check(request: Request, response: Response,
                         user: dict = Depends(current_user)):
        owner_id = _owner(user)
        products = _products(await _body(request))

        async def inspect():
            started = datetime.now(timezone.utc)
            facts = {}
            for identifier in dict.fromkeys(product.identifier for product in products):
                facts[identifier] = await read_exact_product(db, owner_id, identifier)
            return validate_catalog_products(
                products, catalog_by_product_id=facts, checked_at=started,
            )

        verified = await _source(inspect())
        response.headers.update(_HEADERS)
        return {"catalog_validated": True, "items": verified,
                "is_final_cart_quote": False, "order_created": False,
                "can_create_order": False}
