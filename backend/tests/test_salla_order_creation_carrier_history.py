"""Historical carrier choices are tenant-scoped shipment identities, not tariff quotes."""
import asyncio
from datetime import datetime, timezone

from mongomock_motor import AsyncMongoMockClient

from salla_order_creation.carrier_history import HISTORY_SOURCE, read_historical_shipping_company_preview


def test_history_uses_latest_company_identity_only_for_requested_merchant_and_country():
    db = AsyncMongoMockClient().test
    before = datetime(2026, 11, 2, tzinfo=timezone.utc)
    after = datetime(2026, 11, 3, tzinfo=timezone.utc)

    def row(owner, country, company, name, stamp, order_id=222):
        return {"user_id": owner, "updated_at": stamp, "details": {
            "order_id": order_id, "courier_id": company, "courier_name": name,
            "ship_to": {"country_id": country}, "rate_id": 77231,
        }}

    async def exercise():
        await db.salla_shipment_snapshots.insert_many([
            row("merchant", 1, 345, "Old name", before),
            row("merchant", "1", 345, "Current name", after),
            row("merchant", 44, 4, "Foreign destination", after),
            row("other", 1, 5, "Foreign merchant", after),
            row("merchant", 1, True, "Invalid company", after),
            row("merchant", 1, 999, "No order linkage", after, order_id=None),
        ])
        result = await read_historical_shipping_company_preview(db, "merchant", country_id=1, city_id=88)
        assert result["companies"] == [
            {"shipping_company_id": 345, "name": "Current name", "source": HISTORY_SOURCE},
        ]
        assert result["destination_city_id"] == 88
        assert result["history_read_verified"] is True
        assert result["provider_read_verified"] is False
        assert result["can_create_order"] is False
        empty = await read_historical_shipping_company_preview(db, "none", country_id=1, city_id=88)
        assert empty["companies"] == []
        assert empty["status"] == "no_companies"

    asyncio.run(exercise())


def test_history_reads_saved_order_shipments_and_prefers_matching_country():
    db = AsyncMongoMockClient().test

    def order(owner, code, name, country=None):
        shipment = {"courier_id": code, "courier_name": name, "rate_id": 771}
        if country is not None:
            shipment["ship_to"] = {"country_id": country}
        return {"user_id": owner, "raw_by_source": {"salla_direct": {"shipments": [shipment]}}}

    async def exercise():
        await db.unified_orders.insert_many([
            order("merchant", 123, "Country unknown"),
            order("merchant", "345", "Local company", "100"),
            order("merchant", 456, "Different country", 400),
            order("another", 789, "Another merchant", 100),
        ])
        local = await read_historical_shipping_company_preview(db, "merchant", country_id=100, city_id=9)
        assert local["companies"] == [
            {"shipping_company_id": 345, "name": "Local company", "source": HISTORY_SOURCE},
        ]
        unlabeled = await read_historical_shipping_company_preview(db, "merchant", country_id=200, city_id=19)
        assert unlabeled["companies"] == [
            {"shipping_company_id": 123, "name": "Country unknown", "source": HISTORY_SOURCE},
        ]

    asyncio.run(exercise())
