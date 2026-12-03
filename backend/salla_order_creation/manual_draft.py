"""Owner-only manual order draft reads. No quote or order writer is mounted here."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

from fastapi import BackgroundTasks, Depends, HTTPException, Query, Request, Response

from .catalog_validation import CartUnverified, validate_catalog_products
from .city_catalog import claim_city_catalog_refresh, refresh_city_catalog
from .carrier_history import read_historical_shipping_company_preview
from .http_limits import BodyTooLarge, read_bounded_action_body
from .order_options import (
    MANUAL_COUNTRY_CODES, MANUAL_LOCATION_MAX_ID, DestinationPaginationDenied, OrderOptionsDenied,
    read_manual_country_choices, read_manual_city_choices,
    read_manual_district_choices, resolve_selected_destination,
)
from .payload import Product
from .readers import (
    SourceUnavailable, read_checkout_payment_methods, read_exact_product,
)

_HEADERS = {"Cache-Control": "no-store"}
_MAX_ID = 9007199254740991
_TIMEOUT = 18
_LOCATION_TIMEOUT = 60
_CHECKOUT_TIMEOUT = 75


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


async def _source(awaitable, *, timeout=_TIMEOUT):
    try:
        return await asyncio.wait_for(awaitable, timeout=timeout)
    except asyncio.TimeoutError:
        raise _fail(504, "manual_source_timeout") from None
    except DestinationPaginationDenied as exc:
        if exc.diagnostic["endpoint"] == "cities" and exc.diagnostic["reason"] == "page_limit":
            raise _fail(409, "salla_city_catalog_refresh_required") from None
        raise _fail(409, "manual_source_unavailable") from None
    except OrderOptionsDenied as exc:
        code = ("salla_city_catalog_refresh_required" if str(exc) == "salla_destination_city_catalog_stale"
                else "manual_source_unavailable")
        raise _fail(409, code) from None
    except SourceUnavailable:
        raise _fail(409, "manual_source_unavailable") from None
    except CartUnverified:
        raise _fail(409, "manual_cart_unverified") from None
    except Exception:
        raise _fail(503, "manual_source_unavailable") from None


def _destination_fields(data, *, checkout=False):
    expected = {"country_code", "country_id", "city_id", "district_id"}
    if checkout:
        expected.add("postal_code")
    code = data.get("country_code")
    country_id, city_id, district_id = (data.get(k) for k in ("country_id", "city_id", "district_id"))
    if (set(data) != expected or type(code) is not str or code not in MANUAL_COUNTRY_CODES
            or type(country_id) is not int or not 0 < country_id <= MANUAL_LOCATION_MAX_ID
            or type(city_id) is not int or not 0 < city_id <= MANUAL_LOCATION_MAX_ID
            or (district_id is not None and (type(district_id) is not int
                                             or not 0 < district_id <= MANUAL_LOCATION_MAX_ID))):
        raise _fail(400, "invalid_manual_destination")
    return {"country_code": code, "country_id": country_id,
            "city_id": city_id, "district_id": district_id}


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

    @router.get("/manual-draft/countries")
    async def countries(response: Response, user: dict = Depends(current_user)):
        owner_id = _owner(user)
        items = await _source(read_manual_country_choices(db, owner_id), timeout=_LOCATION_TIMEOUT)
        response.headers.update(_HEADERS)
        return {"items": items, "source": "salla_metadata"}

    @router.post("/manual-draft/cities/refresh", status_code=202)
    async def refresh_cities(response: Response, background: BackgroundTasks,
                             country_code: str = Query(min_length=2, max_length=2),
                             country_id: int = Query(ge=1, le=MANUAL_LOCATION_MAX_ID),
                             user: dict = Depends(current_user)):
        owner_id = _owner(user)
        if country_code not in MANUAL_COUNTRY_CODES:
            raise _fail(400, "invalid_manual_destination")
        countries = await _source(read_manual_country_choices(db, owner_id), timeout=_LOCATION_TIMEOUT)
        if not any(row["code"] == country_code and row["id"] == country_id for row in countries):
            raise _fail(409, "salla_destination_country_ambiguous")
        token = await _source(claim_city_catalog_refresh(db, owner_id, country_code))
        if token is not None:
            background.add_task(refresh_city_catalog, db, owner_id, country_code, country_id, token)
        response.headers.update(_HEADERS)
        return {"state": "refresh_started" if token else "refresh_in_progress"}

    @router.get("/manual-draft/cities")
    async def cities(response: Response, country_code: str = Query(min_length=2, max_length=2),
                     country_id: int = Query(ge=1, le=MANUAL_LOCATION_MAX_ID),
                     user: dict = Depends(current_user)):
        owner_id = _owner(user)
        if country_code not in MANUAL_COUNTRY_CODES:
            raise _fail(400, "invalid_manual_destination")
        items = await _source(read_manual_city_choices(
            db, owner_id, country_code=country_code, country_id=country_id,
        ), timeout=_LOCATION_TIMEOUT)
        response.headers.update(_HEADERS)
        return {"items": items, "source": "salla_metadata",
                "country_code": country_code, "country_id": country_id}

    @router.get("/manual-draft/districts")
    async def districts(response: Response, country_code: str = Query(min_length=2, max_length=2),
                        country_id: int = Query(ge=1, le=MANUAL_LOCATION_MAX_ID),
                        city_id: int = Query(ge=1, le=MANUAL_LOCATION_MAX_ID),
                        user: dict = Depends(current_user)):
        owner_id = _owner(user)
        if country_code not in MANUAL_COUNTRY_CODES:
            raise _fail(400, "invalid_manual_destination")
        items = await _source(read_manual_district_choices(
            db, owner_id, country_code=country_code, country_id=country_id, city_id=city_id,
        ), timeout=_LOCATION_TIMEOUT)
        response.headers.update(_HEADERS)
        return {"items": items, "source": "salla_metadata", "country_id": country_id,
                "country_code": country_code, "city_id": city_id}

    @router.post("/manual-draft/destination")
    async def destination(request: Request, response: Response,
                          user: dict = Depends(current_user)):
        owner_id = _owner(user)
        data = await _body(request)
        selection = _destination_fields(data)
        facts = await _source(resolve_selected_destination(
            db, owner_id, **selection,
        ), timeout=_LOCATION_TIMEOUT)
        response.headers.update(_HEADERS)
        return {"destination": facts, "destination_verified": True,
                "full_address_verified": False, "order_created": False}

    @router.post("/manual-draft/checkout-options")
    async def checkout_options(request: Request, response: Response,
                               user: dict = Depends(current_user)):
        owner_id = _owner(user)
        data = await _body(request)
        selection = _destination_fields(data, checkout=True)
        postal = data.get("postal_code")
        if (postal is not None and (type(postal) is not str
                or not 1 <= len(postal) <= 20 or not postal.isalnum())):
            raise _fail(400, "invalid_manual_destination")

        async def inspect():
            facts = await resolve_selected_destination(db, owner_id, **selection)
            companies, methods = [], []
            shipping_status, payment_status = "source_unavailable", "source_unavailable"
            shipping_read_verified, shipping_history_verified, shipping_scope_claimed = False, False, None
            try:
                preview = await read_historical_shipping_company_preview(
                    db, owner_id, country_id=facts["country_id"], city_id=facts["city_id"],
                    postal_code=postal,
                )
                companies = preview["companies"]
                shipping_status = preview["status"]
                shipping_read_verified = preview["provider_read_verified"]
                shipping_history_verified = preview.get("history_read_verified") is True
                shipping_scope_claimed = preview["scope_claimed"]
            except SourceUnavailable:
                pass
            try:
                payment = await read_checkout_payment_methods(db, owner_id)
                from .manual_bank_receipt import manual_bank_pilot_enabled
                supported = ("mada", "credit_card", "bank") if manual_bank_pilot_enabled(owner_id) else ("mada", "credit_card")
                methods = [method for method in supported
                           if method in payment["eligible_create_order_method_candidates"]]
                payment_status = "candidate_only" if methods else "no_methods"
            except SourceUnavailable:
                pass
            return {"destination": facts, "shipping_companies": companies,
                    "shipping_pricing_mode": "salla_post_create",
                    "shipping_status": shipping_status,
                    "shipping_provider_read_verified": shipping_read_verified,
                    "shipping_history_verified": shipping_history_verified,
                    "shipping_scope_claimed": shipping_scope_claimed,
                    "payment_methods": methods,
                    "payment_status": payment_status, "is_final_cart_quote": False,
                    "carrier_payment_eligibility_verified": False, "can_create_order": False}

        result = await _source(inspect(), timeout=_CHECKOUT_TIMEOUT)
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
