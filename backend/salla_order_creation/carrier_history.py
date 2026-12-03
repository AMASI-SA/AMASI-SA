"""Read previously used Salla carrier identities from merchant-owned history."""

from .readers import SourceUnavailable, _positive_id


HISTORY_SOURCE = "salla_shipment_history"
_MAX_ID = 9007199254740991
_RAW_ORDER = "raw_by_source.salla_direct"
_SCAN_LIMIT = 500
_CARRIER_LIMIT = 100


def _stored_id(value):
    if isinstance(value, int) and not isinstance(value, bool):
        number = int(value)
    elif (type(value) is str and value.isascii() and value.isdecimal()
          and 1 <= len(value) <= 16 and value[0] != "0"):
        number = int(value)
    else:
        return None
    return number if 0 < number <= _MAX_ID else None


def _add_company(companies, shipment):
    company_id = _stored_id(shipment.get("courier_id"))
    name = shipment.get("courier_name")
    if (company_id is not None and type(name) is str and 1 <= len(name.strip()) <= 180
            and len(companies) < _CARRIER_LIMIT):
        companies.setdefault(company_id, {
            "shipping_company_id": company_id, "name": name.strip(), "source": HISTORY_SOURCE,
        })


def _country_from(address):
    return _stored_id(address.get("country_id")) if isinstance(address, dict) else None


async def read_historical_shipping_company_preview(db, user_id, *, country_id, city_id, postal_code=None):
    """Bind candidates to the draft request; history does not prove current coverage."""
    if not user_id:
        raise SourceUnavailable("merchant_scope_missing")
    country_id = _positive_id(country_id)
    city_id = _positive_id(city_id)
    rows = db.salla_shipment_snapshots.find(
        {
            "user_id": user_id,
            "details.order_id": {"$exists": True},
            "details.ship_to.country_id": {"$in": [country_id, str(country_id)]},
        },
        {"_id": 0, "details.order_id": 1, "details.courier_id": 1, "details.courier_name": 1},
    ).sort("updated_at", -1).limit(_SCAN_LIMIT)
    companies = {}
    async for row in rows:
        shipment = row.get("details") or {}
        if isinstance(shipment, dict) and _stored_id(shipment.get("order_id")) is not None:
            _add_company(companies, shipment)
        if len(companies) == _CARRIER_LIMIT:
            break

    # Order synchronization can retain native shipments without ever saving a
    # separate shipment webhook snapshot. Project only carrier and country fields.
    if len(companies) < _CARRIER_LIMIT:
        orders = db.unified_orders.find(
            {"user_id": user_id, f"{_RAW_ORDER}.shipments.courier_id": {"$exists": True}},
            {"_id": 0, **{
                f"{_RAW_ORDER}.{field}": 1 for field in (
                    "shipments.courier_id", "shipments.courier_name", "shipments.ship_to.country_id",
                    "shipping.address.country_id", "shipping_address.country_id",
                )
            }},
        ).sort("order_date", -1).limit(_SCAN_LIMIT)
        country_unknown = {}
        async for row in orders:
            by_source = row.get("raw_by_source")
            raw = by_source.get("salla_direct") if isinstance(by_source, dict) else None
            if not isinstance(raw, dict):
                continue
            shipping = raw.get("shipping")
            address = shipping.get("address") if isinstance(shipping, dict) else None
            order_country = _country_from(address) or _country_from(raw.get("shipping_address"))
            shipments = raw.get("shipments")
            for shipment in shipments if isinstance(shipments, list) else []:
                if not isinstance(shipment, dict):
                    continue
                saved_country = _country_from(shipment.get("ship_to")) or order_country
                if saved_country == country_id:
                    _add_company(companies, shipment)
                elif saved_country is None:
                    _add_company(country_unknown, shipment)
            if len(companies) == _CARRIER_LIMIT:
                break
        # Old provider order records can lack a destination country ID, but
        # their carrier ID still proves use by this merchant. Never substitute
        # carriers whose saved country explicitly differs from the request.
        if not companies:
            companies = country_unknown
    return {
        "companies": list(companies.values()),
        "status": "companies_available" if companies else "no_companies",
        "provider_read_verified": False,
        "history_read_verified": True,
        "scope_claimed": None,
        "destination_country_id": country_id,
        "destination_city_id": city_id,
        "can_create_order": False,
    }
