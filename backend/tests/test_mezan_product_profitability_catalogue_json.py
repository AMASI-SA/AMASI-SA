"""Native catalogue timestamps must remain valid JSON on no-order reads."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json

from bson import BSON
import httpx
import pytest

from product_v2_routes import normalize_salla_product
from tests.test_mezan_mcp_finance_read import h, mongo_uri, records
from tests.test_mezan_mcp_ads_decision import source_order


UTC = timezone.utc
RIYADH = timezone(timedelta(hours=3))
SYNCED_AT = datetime(2026, 12, 26, 10, tzinfo=UTC)
ARGUMENTS = {"sku": "AMS10011", "limit": 5, "period": "custom",
             "from_date": "2026-11-27", "to_date": "2026-12-26"}
PRIVATE = "private.catalogue@example.test +966555555555"


def catalogue_product(owner, *, identity="synthetic-product", synced_at=SYNCED_AT):
    return normalize_salla_product(
        {"id": identity, "sku": "AMS10011", "price": 23, "name": PRIVATE,
         "description": PRIVATE, "customer_phone": PRIVATE},
        user_id=owner, synced_at=synced_at,
    )


async def product_call(h, **arguments):
    before = await records(h.db)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=h.app, raise_app_exceptions=False),
                                 base_url="https://test") as web:
        response = await web.post("/api/ai/mcp", headers={"Authorization": "Bearer synthetic"}, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": "mezan_product_profitability", "arguments": {**ARGUMENTS, **arguments},
            },
        })
    assert await records(h.db) == before, "A read must not alter native financial or catalogue state"
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["result"]["isError"] is False, body
    result = body["result"]
    payload = result["structuredContent"]
    assert json.loads(result["content"][0]["text"]) == payload
    assert payload["read_only"] is True and payload["unknown_is_zero"] is False
    assert "private" not in response.text and "+966555555555" not in response.text
    return payload


def assert_unknown_catalogue_row(row, stamp):
    assert row["source_updated_at"] == stamp
    assert row["sku"] == "AMS10011" and row["confirmed_orders"] == 0
    assert row["complete"] is False and row["product_cost_sar"] is None
    assert row["profit_before_ads_sar"] is None and row["profit_after_ads_sar"] is None
    assert row["missing_data"] == ["no_confirmed_order_cost_evidence_in_period"]
    assert row["catalogue_price_sar"] == 23
    assert row["catalogue_price_is_actual_order_price"] is False


def catalogue_source_stamp(payload):
    sources = [row for row in payload["sources"] if row["source"] == "mezan_products_v2"]
    assert len(sources) == 1
    return sources[0]["last_source_update"]


@pytest.mark.asyncio
async def test_native_bson_catalogue_datetime_without_orders_returns_http200_json(h):
    product = catalogue_product(h.identity.tenant_id)
    assert isinstance(product["last_synced_at"], datetime)  # The real product sync contract.
    await h.db.mezan_products_v2.insert_one(product)
    payload = await product_call(h)
    assert len(payload["items"]) == 1 and payload["complete"] is False
    assert_unknown_catalogue_row(payload["items"][0], "2026-12-26T10:00:00+00:00")
    assert catalogue_source_stamp(payload) == "2026-12-26T10:00:00+00:00"


@pytest.mark.asyncio
@pytest.mark.parametrize("last_synced,source_updated,expected", [
    (None, None, None),
    ("2026-12-26T10:00:00Z", None, "2026-12-26T10:00:00Z"),
    ("2026-12-26T13:00:00+03:00", None, "2026-12-26T13:00:00+03:00"),
    ("2026-12-26T10:00:00", None, "2026-12-26T10:00:00"),  # Existing DATE string policy.
    (datetime(2026, 12, 26, 13, tzinfo=RIYADH), None, "2026-12-26T10:00:00+00:00"),
    (datetime(2026, 12, 26, 10), None, "2026-12-26T10:00:00+00:00"),  # BSON UTC decoding.
    (None, datetime(2026, 12, 25, 13, tzinfo=RIYADH), "2026-12-25T10:00:00+00:00"),
    (None, "2026-12-25T13:00:00+03:00", "2026-12-25T13:00:00+03:00"),
    ("2026-02-30T10:00:00Z", None, None),
    (PRIVATE, "2026-12-25T10:00:00Z", None),  # Preserve selection precedence; never echo PII.
    ({"name": PRIVATE, "date": "2026-12-26T10:00:00Z"}, None, None),
    (["2026-12-26T10:00:00Z", PRIVATE], None, None),
    (123456, None, None),
    (True, None, None),
])
async def test_catalogue_timestamp_keeps_native_date_policy_and_invalid_values_unknown(
        h, last_synced, source_updated, expected):
    product = catalogue_product(h.identity.tenant_id)
    product.update(last_synced_at=last_synced, source_updated_at=source_updated)
    await h.db.mezan_products_v2.insert_one(product)
    payload = await product_call(h)
    assert len(payload["items"]) == 1
    assert_unknown_catalogue_row(payload["items"][0], expected)
    assert catalogue_source_stamp(payload) == (source_updated if last_synced == PRIVATE else expected)


@pytest.mark.asyncio
async def test_catalogue_timestamp_does_not_change_native_order_or_owner_pagination(h):
    owner = h.identity.tenant_id
    await h.db.mezan_products_v2.insert_many([
        catalogue_product(owner, identity="synthetic-2", synced_at=datetime(2026, 12, 25, 13, tzinfo=RIYADH)),
        catalogue_product("foreign-owner", identity="synthetic-0"),
        catalogue_product(owner, identity="synthetic-1"),
    ])
    first = await product_call(h, limit=1)
    assert [row["product_id"] for row in first["items"]] == ["synthetic-1"]
    assert first["next_offset"] == 1
    assert_unknown_catalogue_row(first["items"][0], "2026-12-26T10:00:00+00:00")
    second = await product_call(h, limit=1, offset=first["next_offset"])
    assert [row["product_id"] for row in second["items"]] == ["synthetic-2"]
    assert second["next_offset"] is None
    assert_unknown_catalogue_row(second["items"][0], "2026-12-25T10:00:00+00:00")


@pytest.mark.asyncio
async def test_catalogue_timestamp_keeps_matching_order_costs_unknown_and_period_filtering(h):
    owner = h.identity.tenant_id
    await h.db.mezan_products_v2.insert_one(catalogue_product(owner))
    await h.db.unified_orders.insert_one(source_order(
        user_id=owner, order_date="2026-11-19", created_at_utc="2026-11-19T10:00:00+00:00",
        updated_at="2026-12-26T10:00:00+00:00", customer_name=PRIVATE, customer_phone=PRIVATE,
        products=[{"id": "synthetic-line", "product_id": "synthetic-product", "sku": "AMS10011",
                   "quantity": 1, "total_price": 345}],
    ))
    outside = await product_call(h)
    assert_unknown_catalogue_row(outside["items"][0], "2026-12-26T10:00:00+00:00")
    matching = await product_call(h, from_date="2026-11-19", to_date="2026-11-19")
    row = matching["items"][0]
    assert row["confirmed_orders"] == 1 and row["complete"] is False
    assert row["product_cost_sar"] is None
    assert row["profit_before_ads_sar"] is None and row["profit_after_ads_sar"] is None
    assert row["break_even_cpa_sar"] is None and row["target_cpa_sar"] is None
    assert row["order_margin_before_shared_operating_expenses_sar"] is None
    assert row["native_order_margin_complete"] is False
    assert row["source_updated_at"] == "2026-12-26T10:00:00+00:00"


@pytest.mark.parametrize("field", ["updated_at", "observed_at", "last_synced_at", "source_updated_at"])
def test_source_timestamp_metadata_keeps_read_accounting_and_latest_valid_date(field):
    from mezan_mcp.ads_decision_sources import DecisionDatabase

    rows = [
        {field: PRIVATE},
        {field: {"date": PRIVATE}},
        {field: [PRIVATE]},
        {field: None},
        {field: "2026-02-30T10:00:00Z"},
        {field: datetime(2026, 12, 25, 10, tzinfo=UTC)},
        {field: "2026-12-26T10:00:00+00:00"},
    ]
    original = deepcopy(rows)
    db = DecisionDatabase(None, "synthetic-owner")
    db.consume("unified_orders", rows)
    assert rows == original
    assert db.rows == len(rows) and db.bytes == sum(len(BSON.encode(row)) for row in rows)
    assert list(db.evidence) == ["unified_orders"]
    assert db.evidence["unified_orders"]["last_source_update"] == "2026-12-26T10:00:00+00:00"
    db.consume("unified_orders", [{field: PRIVATE}])
    assert db.evidence["unified_orders"]["last_source_update"] == "2026-12-26T10:00:00+00:00"
    assert "private" not in json.dumps(db.evidence) and "+966555555555" not in json.dumps(db.evidence)
