"""Read-only Salla source facts for assisted order research and draft selection.

These facts NEVER become a final server-confirmed checkout quote on their own.
The shipping-rate endpoint may not know a new cart's weight/options, and
product option price/inventory can change. Fail closed on missing scopes.

Official endpoints (2026-10-06):
  GET /products/{product} requires products.read
  GET /shipping/companies/estimate-rate with city_id/country_id/etc.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Awaitable, Callable
from .capabilities import scope_claims
from .privacy_http_logs import private_http_request_logs

# Import the full Salla runtime lazily: this pure reader and its synthetic
# tests must not require FastAPI or Mongo connections merely at import time.


def _resolve_salla_readers(request, integration_reader):
    if request is None or integration_reader is None:
        from salla_integration.service import call_salla, get_integration
        request = request or call_salla
        integration_reader = integration_reader or get_integration
    return request, integration_reader


class SourceUnavailable(ValueError):
    pass


def _positive_id(value: Any) -> int:
    if type(value) is not int or value < 1:
        raise SourceUnavailable("positive_provider_id_required")
    return value


def _money_sar(value: Any) -> str:
    if not isinstance(value, dict) or value.get("currency") != "SAR":
        raise SourceUnavailable("sar_amount_unavailable")
    try:
        amount = Decimal(str(value["amount"]))
    except (KeyError, InvalidOperation, ValueError, TypeError) as exc:
        raise SourceUnavailable("invalid_provider_amount") from exc
    if (not amount.is_finite() or amount < 0 or
            amount.as_tuple().exponent < -2):
        raise SourceUnavailable("untrusted_provider_amount")
    return f"{amount:.2f}"


async def _scope(db: Any, user_id: str, scope: str, read_integration) -> None:
    if not user_id:
        raise SourceUnavailable("merchant_scope_missing")
    record = await read_integration(db, user_id)
    scopes = scope_claims((record or {}).get("scope"))
    # A read_write OAuth grant permits the corresponding read. Check the
    # actual stored merchant token scope, NOT the app's requested scopes.
    accepted = {scope}
    if scope.endswith(".read"):
        accepted.add(scope.removesuffix(".read") + ".read_write")
    elif scope.endswith(".read_write"):
        accepted.add(scope.removesuffix(".read_write") + ".read")
    if (not record or record.get("status") != "connected"
            or not scopes.intersection(accepted)):
        raise SourceUnavailable(f"{scope}_not_granted")


def _reply_data(response: Any, *, expected_list: bool) -> Any:
    if not isinstance(response, dict) or response.get("success") is False:
        raise SourceUnavailable("salla_read_unsuccessful")
    data = response.get("data")
    valid = isinstance(data, list) if expected_list else isinstance(data, dict)
    if not valid:
        raise SourceUnavailable("salla_read_shape_invalid")
    return data


async def read_exact_product(
    db: Any, user_id: str, product_id: int,
    *, request: Callable[..., Awaitable[dict]] | None = None,
    integration_reader: Callable[..., Awaitable[dict]] | None = None,
) -> dict:
    """Return current catalog facts, never a ready-to-POST final quote."""
    identifier = _positive_id(product_id)
    request, integration_reader = _resolve_salla_readers(request, integration_reader)
    await _scope(db, user_id, "products.read", integration_reader)
    response = await request(db, user_id, "GET", f"/products/{identifier}")
    product = _reply_data(response, expected_list=False)
    if product.get("id") != identifier:
        raise SourceUnavailable("product_id_mismatch")
    if product.get("is_available") is not True or product.get("status") != "sale":
        raise SourceUnavailable("product_not_sellable")

    # Quantity may be a string. An unknown stock field cannot be called "in stock".
    inventory = product.get("quantity")
    unlimited = product.get("unlimited_quantity") is True
    if not unlimited:
        if isinstance(inventory, bool) or not str(inventory).isdigit():
            raise SourceUnavailable("product_quantity_unverified")
        if int(inventory) < 1:
            raise SourceUnavailable("product_out_of_stock")
    amount = _money_sar(product.get("taxed_price"))
    option_facts = []
    for opt in product.get("options") or []:
        if not isinstance(opt, dict) or type(opt.get("id")) is not int:
            raise SourceUnavailable("product_options_incomplete")
        values = []
        for value in opt.get("values") or []:
            if not isinstance(value, dict) or type(value.get("id")) is not int:
                raise SourceUnavailable("option_value_invalid")
            values.append({
                "value_id": value["id"],
                "name": str(value.get("name") or "")[:120],
                "out_of_stock": value.get("is_out_of_stock") is True,
                "price_delta_sar": _money_sar(value.get("price")),
            })
        option_facts.append({
            "option_id": opt["id"],
            "name": str(opt.get("name") or "")[:120],
            "type": str(opt.get("type") or "")[:40],
            "required": opt.get("required") is True,
            "characters_limit": opt.get("characters_limit"),
            "visibility": str(opt.get("visibility") or "always")[:40],
            "visibility_condition_type": opt.get("visibility_condition_type"),
            "visibility_condition_option": opt.get("visibility_condition_option"),
            "visibility_condition_value": opt.get("visibility_condition_value"),
            "values": values,
        })
    variant_facts = []
    for variant in product.get("skus") or []:
        if (not isinstance(variant, dict) or type(variant.get("id")) is not int or
                variant["id"] <= 0 or
                not isinstance(variant.get("related_option_values"), list)):
            raise SourceUnavailable("unverified_product_variant")
        values = variant["related_option_values"]
        if (any(type(v) is not int or v < 1 for v in values) or
                len(values) != len(set(values))):
            raise SourceUnavailable("invalid_variant_value_id")
        sku_unlimited = variant.get("unlimited_quantity") is True
        stock = variant.get("stock_quantity")
        if not sku_unlimited:
            if isinstance(stock, bool) or not str(stock).isdigit():
                raise SourceUnavailable("variant_stock_unverified")
            stock = int(stock)
        variant_facts.append({
            "variant_id": variant["id"],
            **({"on_sale": variant["has_special_price"]} if type(variant.get("has_special_price")) is bool else {}),
            "selected_option_value_ids": sorted(values),
            "available_quantity": None if sku_unlimited else stock,
            "provider_variant_price_sar": _money_sar(variant.get("price")),
        })
    return {
        "product_id": identifier,
        "name": str(product.get("name") or "")[:250],
        "taxed_base_price_sar": amount,
        "sale_price": product.get("sale_price"),
        "category_ids": ([c["id"] for c in product["categories"]]
                         if isinstance(product.get("categories"), list) and
                         all(isinstance(c, dict) and type(c.get("id")) is int
                             for c in product["categories"]) else None),
        "brand_id": ((product.get("brand") or {}).get("id")
                     if isinstance(product.get("brand"), dict) else None),
        "available_quantity": None if unlimited else int(inventory),
        "options": option_facts,
        "variants": variant_facts,
        "source": "salla_product_details",
        "can_use_as_final_quote": False,
    }


def _shipping_estimate_params(country_id, city_id, postal_code):
    country_id = _positive_id(country_id)
    city_id = _positive_id(city_id)
    if postal_code is not None:
        if (not isinstance(postal_code, str) or len(postal_code) > 20 or
                not postal_code.isalnum()):
            raise SourceUnavailable("invalid_postal_code")
    params = {"country_id": country_id, "city_id": city_id}
    if postal_code:
        params["postal_code"] = postal_code
    return params


async def _read_shipping_rows(db, user_id, request, params):
    # Standard HTTPX INFO logging prints full URLs, including this private
    # destination. Scope the log guard to this request, not the whole worker.
    with private_http_request_logs():
        response = await request(
            db, user_id, "GET", "/shipping/companies/estimate-rate", params=params
        )
    rows = _reply_data(response, expected_list=True)
    if len(rows) > 100:
        raise SourceUnavailable("too_many_shipping_rates")
    return rows


async def _read_shipping_estimates(db, user_id, request, params):
    country_id, city_id = params["country_id"], params["city_id"]
    rows = await _read_shipping_rows(db, user_id, request, params)
    rates = []
    for row in rows:
        if not isinstance(row, dict):
            raise SourceUnavailable("invalid_shipping_rate_row")
        rate_id = _positive_id(row.get("id"))
        company_id = _positive_id(row.get("company_id"))
        amount = _money_sar(row.get("total"))
        cod_fees = []
        for service in row.get("services") or []:
            if not isinstance(service, dict):
                raise SourceUnavailable("invalid_carrier_service")
            if service.get("name") == "cod":
                cod_fees.append(_money_sar(service.get("amount")))
        rates.append({
            "rate_id": rate_id,
            "shipping_company_id": company_id,
            "destination_country_id": country_id,
            "destination_city_id": city_id,
            "name": str(row.get("title") or "")[:180],
            "estimated_shipping_sar": amount,
            "cod_service_found": bool(cod_fees),
            "cod_fee_estimate_sar": cod_fees[0] if len(cod_fees) == 1 else None,
            "source": "salla_shipping_rate_estimate",
            "is_final_cart_quote": False,
        })
    return rates


async def read_shipping_rate_candidates(
    db: Any, user_id: str,
    *, country_id: int, city_id: int, postal_code: str | None = None,
    request: Callable[..., Awaitable[dict]] | None = None,
    integration_reader: Callable[..., Awaitable[dict]] | None = None,
) -> list[dict]:
    """Transactional preflight retains its existing explicit shipping-scope gate."""
    params = _shipping_estimate_params(country_id, city_id, postal_code)
    request, integration_reader = _resolve_salla_readers(request, integration_reader)
    await _scope(db, user_id, "shipping.read_write", integration_reader)
    return await _read_shipping_estimates(db, user_id, request, params)


def _manual_company_choices(rows):
    """Only carrier identity, never rate IDs, totals, fees, or payment eligibility."""
    choices = {}
    for row in rows:
        if not isinstance(row, dict):
            raise SourceUnavailable("invalid_shipping_rate_row")
        company_id = _positive_id(row.get("company_id"))
        title = row.get("title")
        if (company_id > 9007199254740991 or type(title) is not str
                or not 1 <= len(title.strip()) <= 180):
            raise SourceUnavailable("invalid_shipping_company_choice")
        # Multiple service/rate rows can share one carrier. Keep the first
        # provider label for the company, never substitute a rate ID.
        choices.setdefault(company_id, {
            "shipping_company_id": company_id,
            "name": title.strip(),
            "source": "salla_destination_carrier_options",
        })
    return list(choices.values())


async def read_manual_shipping_company_preview(
    db: Any, user_id: str,
    *, country_id: int, city_id: int, postal_code: str | None = None,
    request: Callable[..., Awaitable[dict]] | None = None,
    integration_reader: Callable[..., Awaitable[dict]] | None = None,
) -> dict:
    """Owner draft reads only carrier identities, without requiring any price.

    Salla's estimate-rate GET documents Bearer authorization without an explicit
    shipping scope (https://docs.salla.dev/6899590e0); its active-company list
    separately requires shipping.read. Try the fixed destination GET with the
    existing merchant OAuth. Provider denial stays denied: no new grants or
    fabricated IDs. No claim of a final price, payment eligibility or creation
    authority. The identity-only online preflight independently validates
    the same fresh destination-bound provider response; rate-based callers
    retain their original strict gate.
    """
    params = _shipping_estimate_params(country_id, city_id, postal_code)
    request, integration_reader = _resolve_salla_readers(request, integration_reader)
    if not user_id:
        raise SourceUnavailable("merchant_scope_missing")
    record = await integration_reader(db, user_id)
    claims = scope_claims((record or {}).get("scope"))
    if (not record or record.get("status") != "connected"
            or not claims.intersection({"metadata.read", "metadata.read_write"})
            or not claims.intersection({"orders.read", "orders.read_write"})):
        raise SourceUnavailable("manual_shipping_preview_not_granted")
    scope_claimed = bool(claims.intersection({"shipping.read", "shipping.read_write"}))
    try:
        companies = _manual_company_choices(await _read_shipping_rows(db, user_id, request, params))
    except SourceUnavailable:
        raise
    except Exception as exc:
        # Only the status classification is exposed; no provider error text,
        # address, OAuth token, or request URL enters the preview response.
        code = getattr(exc, "status_code", None)
        if type(code) is int and code in (401, 403):
            return {"companies": [], "status": "provider_denied",
                    "provider_read_verified": False, "scope_claimed": scope_claimed,
                    "can_create_order": False}
        raise SourceUnavailable("manual_shipping_preview_unavailable") from None
    result = {"companies": companies, "status": "companies_available" if companies else "no_companies",
              "provider_read_verified": True, "scope_claimed": scope_claimed,
              "can_create_order": False}
    if companies:
        result.update(destination_country_id=params["country_id"],
                      destination_city_id=params["city_id"])
    return result


async def read_checkout_payment_methods(
    db: Any, user_id: str,
    *, request: Callable[..., Awaitable[dict]] | None = None,
    integration_reader: Callable[..., Awaitable[dict]] | None = None,
) -> dict:
    """Read current methods, or the owner's confirmed fixed historical subset.

    Without payments.read, only an explicit stored owner approval for this
    merchant may supply historical codes. History alone never claims current
    provider enablement. A granted current catalog always takes precedence.

    The reviewed Create Order builder accepts only card/mada/bank/cod for
    `payment.accepted_methods`. The Payment Methods API exposes additional
    gateway slugs (Apple Pay, STC Pay, BNPL), but the latter cannot be sent
    as unsupported values in that Create Order field.
    """
    request, integration_reader = _resolve_salla_readers(request, integration_reader)
    record = await integration_reader(db, user_id)
    if not ({"payments.read", "payments.read_write"} & scope_claims((record or {}).get("scope"))):
        from .payment_history import read_approved_payment_history
        confirmed = read_approved_payment_history(record, user_id)
        if confirmed is not None:
            return confirmed
    await _scope(db, user_id, "payments.read", integration_reader)
    response = await request(db, user_id, "GET", "/payment/methods")
    rows = _reply_data(response, expected_list=True)
    if len(rows) > 100:
        raise SourceUnavailable("too_many_payment_methods")
    supported = {"credit_card", "mada", "bank", "cod"}
    seen = set()
    extras = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("slug"), str):
            raise SourceUnavailable("invalid_payment_method_response")
        method = row["slug"].strip().lower()
        if not method or len(method) > 100:
            raise SourceUnavailable("invalid_payment_method_slug")
        if method in supported:
            if method in seen:
                raise SourceUnavailable("duplicate_payment_method")
            seen.add(method)
        else:
            extras.add(method)
    return {
        "eligible_create_order_method_candidates": sorted(seen),
        "additional_store_gateway_methods_not_in_create_order_enum": sorted(extras),
        "source": "salla_payment_methods",
        "verified_carrier_eligibility": False,
        "can_create_order": False,
    }
