"""Verify a Salla carrier-rate selection against the shipping address.

A Salla estimate is NOT the final cart shipping price; a later authoritative
cart-wide quote or owner-approved final price is still required before the
customer confirms and Mezan creates a pending-payment order.
"""

from __future__ import annotations

from datetime import datetime,timedelta,timezone
from decimal import Decimal,InvalidOperation
from typing import Any,Sequence

from .carrier_history import HISTORY_SOURCE
from .payload import PendingOrder


class ShippingSelectionUnverified(ValueError):
    pass


def _price(value: Any) -> str:
    try:
        number=Decimal(str(value))
    except (InvalidOperation,TypeError,ValueError) as exc:
        raise ShippingSelectionUnverified("invalid_shipping_price") from exc
    if not number.is_finite() or number < 0 or number.as_tuple().exponent < -2:
        raise ShippingSelectionUnverified("invalid_shipping_price")
    return f"{number:.2f}"


def validate_shipping_selection(
    order: PendingOrder,
    *,
    selected_rate_id: int,
    rate_candidates: Sequence[dict],
    checked_at: datetime,
    now: datetime | None = None,
) -> dict:
    """Allowlisted destination/carrier/COD preflight, NEVER final amount."""
    moment=now or datetime.now(timezone.utc)
    if (
        not isinstance(order,PendingOrder) or
        type(selected_rate_id) is not int or selected_rate_id<=0 or
        not isinstance(rate_candidates, (list,tuple)) or len(rate_candidates)>100 or
        type(checked_at) is not datetime or checked_at.tzinfo is None or
        moment.tzinfo is None or
        not (timedelta(0)<=moment-checked_at<=timedelta(seconds=120))
    ):
        raise ShippingSelectionUnverified("fresh_salla_carrier_quote_required")
    matching=[
        row for row in rate_candidates
        if isinstance(row,dict) and row.get("rate_id")==selected_rate_id
    ]
    if len(matching)!=1:
        raise ShippingSelectionUnverified("unambiguous_carrier_rate_required")
    row=matching[0]
    if row.get("source")!="salla_shipping_rate_estimate" or row.get("is_final_cart_quote") is not False:
        raise ShippingSelectionUnverified("non_authoritative_shipping_rate")
    if (
        row.get("destination_country_id")!=order.ship_to.country or
        row.get("destination_city_id")!=order.ship_to.city
    ):
        raise ShippingSelectionUnverified("shipping_destination_changed")
    if type(row.get("shipping_company_id")) is not int:
        raise ShippingSelectionUnverified("invalid_carrier_id")
    if str(row["shipping_company_id"])!=str(order.courier_id):
        raise ShippingSelectionUnverified("unselected_carrier")
    base=_price(row.get("estimated_shipping_sar"))
    cod_fee=None
    if "cod" in order.accepted_methods:
        if row.get("cod_service_found") is not True:
            raise ShippingSelectionUnverified("cod_not_available_for_carrier")
        cod_fee=_price(row.get("cod_fee_estimate_sar"))
    return {
        "rate_id": selected_rate_id,
        "shipping_company_id": row["shipping_company_id"],
        "destination_country_id": order.ship_to.country,
        "destination_city_id": order.ship_to.city,
        "shipping_estimate_sar": base,
        "cod_fee_estimate_sar": cod_fee,
        "source": "salla_shipping_rate_estimate",
        "is_final_cart_quote": False,
        "can_create_order": False,
    }


def validate_shipping_company_selection(
    order: PendingOrder,
    *,
    selected_company_id: int,
    provider_choices: dict,
    checked_at: datetime,
    now: datetime | None = None,
    bank_review_identity_enabled: bool = False,
) -> dict:
    """Online unpaid intent only: destination-specific identity, not a rate.

    This accepts server-owned carrier history or a fresh Salla GET. Neither
    source authorizes a payment or final shipping price.
    Bank/COD and any prepriced flow must use their existing independent checks.
    """
    moment = now or datetime.now(timezone.utc)
    if (
        not isinstance(order, PendingOrder)
        or not order.accepted_methods
        or not (set(order.accepted_methods).issubset({"mada", "credit_card"})
                or (bank_review_identity_enabled is True and order.accepted_methods == ["bank"]))
        or type(selected_company_id) is not int
        or not 0 < selected_company_id <= 9007199254740991
        or type(checked_at) is not datetime or checked_at.tzinfo is None
        or moment.tzinfo is None
        or not timedelta(0) <= moment - checked_at <= timedelta(seconds=120)
    ):
        raise ShippingSelectionUnverified("fresh_online_carrier_identity_required")
    if (not isinstance(provider_choices, dict)
            or provider_choices.get("status") != "companies_available"
            or provider_choices.get("can_create_order") is not False
            or type(provider_choices.get("destination_country_id")) is not int
            or type(provider_choices.get("destination_city_id")) is not int
            or provider_choices["destination_country_id"] != order.ship_to.country
            or provider_choices["destination_city_id"] != order.ship_to.city):
        raise ShippingSelectionUnverified("carrier_source_or_destination_unverified")
    if provider_choices.get("history_read_verified") is True:
        source = HISTORY_SOURCE
    elif provider_choices.get("provider_read_verified") is True:
        source = "salla_destination_carrier_options"
    else:
        raise ShippingSelectionUnverified("carrier_source_or_destination_unverified")
    companies = provider_choices.get("companies")
    if not isinstance(companies, list) or not 1 <= len(companies) <= 100:
        raise ShippingSelectionUnverified("invalid_carrier_choices")
    seen = set()
    for company in companies:
        if (not isinstance(company, dict)
                or company.get("source") != source
                or type(company.get("shipping_company_id")) is not int
                or not 0 < company["shipping_company_id"] <= 9007199254740991
                or company["shipping_company_id"] in seen
                or type(company.get("name")) is not str
                or not 1 <= len(company["name"].strip()) <= 180):
            raise ShippingSelectionUnverified("invalid_carrier_choices")
        seen.add(company["shipping_company_id"])
    if selected_company_id not in seen or str(selected_company_id) != str(order.courier_id):
        raise ShippingSelectionUnverified("unselected_carrier")
    return {
        "shipping_company_id": selected_company_id,
        "destination_country_id": order.ship_to.country,
        "destination_city_id": order.ship_to.city,
        "source": source,
        "is_final_cart_quote": False,
        "can_create_order": False,
        "shipping_price_verified": False,
        "carrier_payment_eligibility_verified": False,
    }
