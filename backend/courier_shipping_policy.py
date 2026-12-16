"""Pure courier pricing policy. It never reads customer profiles or writes money."""
from decimal import Decimal, InvalidOperation
import re
import unicodedata


def city_key(value):
    if not isinstance(value, str):
        return ""
    text = "".join(c for c in unicodedata.normalize("NFKD", value) if not unicodedata.combining(c))
    text = re.sub(r"[\s_\-]+", " ", text.strip().casefold()).replace("ـ", "")
    return "riyadh" if text in {"الرياض", "riyadh", "ar riyadh", "arriyadh"} else text


def _amount(value):
    try:
        result = Decimal(str(value))
        if isinstance(value, bool) or not result.is_finite() or result <= 0 or result != result.quantize(Decimal(".01")):
            raise ValueError
        return result
    except (ValueError, InvalidOperation, ArithmeticError, TypeError):
        raise ValueError("shipping_city_rate_amount_invalid") from None


def policy_terms(row):
    """Default policies add no keys, preserving existing approved contract hashes."""
    mode = row.get("pricing_mode", "flat")
    recognition = row.get("fee_recognition_status", "delivered")
    if mode not in {"flat", "city"}:
        raise ValueError("shipping_pricing_mode_invalid")
    if recognition not in {"delivered", "out_for_delivery"}:
        raise ValueError("shipping_fee_recognition_status_invalid")
    result = {}
    if recognition != "delivered":
        if row.get("payment_mode") == "prepaid" or row.get("is_deferred") is False:
            raise ValueError("shipping_dispatch_policy_requires_deferred_payment")
        result["fee_recognition_status"] = recognition
    if mode == "flat":
        return result
    _amount(row.get("cost_per_order", row.get("cost")))
    rates = row.get("city_rates")
    if not isinstance(rates, list) or not rates or len(rates) > 100:
        raise ValueError("shipping_city_rates_required")
    seen, normalized = set(), []
    for rate in rates:
        if not isinstance(rate, dict) or set(rate) != {"cities", "cost_per_order"}:
            raise ValueError("shipping_city_rate_invalid")
        cities = rate["cities"]
        if (not isinstance(cities, list) or not cities or len(cities) > 20
                or any(not isinstance(city, str) or not city_key(city) or len(city) > 100
                       or any(ord(c) < 32 for c in city) for city in cities)):
            raise ValueError("shipping_city_name_invalid")
        keys = {city_key(city) for city in cities}
        if seen & keys:
            raise ValueError("shipping_city_rate_ambiguous")
        seen.update(keys)
        normalized.append({"cities": [city.strip() for city in cities],
                           "cost_per_order": format(_amount(rate["cost_per_order"]), ".2f")})
    result.update(pricing_mode="city", city_rates=normalized)
    return result


def _label(value):
    if isinstance(value, dict):
        value = value.get("name_ar") or value.get("name") or value.get("name_en")
    return value.strip() if isinstance(value, str) else ""


def _country(value):
    if isinstance(value, dict):
        value = value.get("code") or value.get("iso_code") or value.get("country_code") or _label(value)
    key = city_key(value)
    return "SA" if key in {"sa", "sau", "saudi arabia", "kingdom of saudi arabia", "السعودية",
                            "المملكة العربية السعودية"} else key.upper()


def destination(order, source=None):
    """Use current delivery addresses; a customer's profile city is not a destination."""
    if not isinstance(order, dict):
        return None
    source = source if isinstance(source, dict) else {}
    shipping = order.get("shipping") if isinstance(order.get("shipping"), dict) else {}
    candidates = [order.get("shipping_address_raw"), order.get("shipping_address"),
                  shipping.get("address"), shipping.get("ship_to")]
    current = source.get("salla_shipping_current") or order.get("salla_shipping_current") or {}
    shipments = order.get("shipments") or []
    if isinstance(shipments, list) and isinstance(current, dict):
        matched = [s for s in shipments if isinstance(s, dict) and
                   (str(s.get("id")) == str(current.get("shipment_id")) if current.get("shipment_id") else len(shipments) == 1)]
        if len(matched) == 1:
            candidates.extend([matched[0].get("ship_to"), matched[0].get("shipping_address")])
    def parsed(address):
        return {"city": _label(address.get("city") or address.get("city_name")),
                "country": _country(address.get("country_code") or address.get("country")
                                    or address.get("country_name"))}
    verified = order.get("_mezan_current_shipping_address")
    if isinstance(verified, dict) and verified:
        return parsed(verified)
    addresses = [parsed(a) for a in candidates if isinstance(a, dict) and a]
    if addresses:
        if (len({city_key(a["city"]) for a in addresses if a["city"]}) > 1
                or len({a["country"] for a in addresses if a["country"]}) > 1):
            return {"ambiguous": True}
        return next((a for a in addresses if a["city"] and a["country"]), addresses[0])
    if order.get("shipping_city"):
        return {"city": _label(order["shipping_city"]), "country": _country(order.get("shipping_country"))}
    return None


def base_price(terms, destination=None):
    if terms.get("pricing_mode", "flat") == "flat":
        return _amount(terms.get("cost_per_order", terms.get("cost")))
    normalized = policy_terms(terms)
    if not destination:
        raise ValueError("shipping_destination_missing")
    if destination.get("ambiguous"):
        raise ValueError("shipping_destination_ambiguous")
    city = city_key(destination.get("city"))
    if not city:
        raise ValueError("shipping_destination_city_missing")
    country = _country(destination.get("country"))
    if not country:
        raise ValueError("shipping_destination_country_missing")
    if country != "SA":
        raise ValueError("shipping_destination_outside_saudi_arabia")
    matches = [r for r in normalized["city_rates"] if city in {city_key(c) for c in r["cities"]}]
    if len(matches) > 1:
        raise ValueError("shipping_city_rate_ambiguous")
    return _amount(matches[0]["cost_per_order"] if matches else terms.get("cost_per_order", terms.get("cost")))
