"""Read previously used Salla carrier identities from merchant-owned shipment snapshots."""

from .readers import SourceUnavailable, _positive_id


HISTORY_SOURCE = "salla_shipment_history"
_MAX_ID = 9007199254740991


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
    ).sort("updated_at", -1).limit(500)
    companies = {}
    async for row in rows:
        shipment = row.get("details") or {}
        company_id = shipment.get("courier_id")
        order_id = shipment.get("order_id")
        name = shipment.get("courier_name")
        if (not order_id or type(company_id) is not int or not 0 < company_id <= _MAX_ID
                or type(name) is not str or not 1 <= len(name.strip()) <= 180):
            continue
        companies.setdefault(company_id, {
            "shipping_company_id": company_id, "name": name.strip(), "source": HISTORY_SOURCE,
        })
        if len(companies) == 100:
            break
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
