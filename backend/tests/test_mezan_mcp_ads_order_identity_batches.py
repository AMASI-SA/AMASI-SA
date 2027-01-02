"""Canonical order identity must stay unique across bounded source batches."""
from copy import deepcopy
from datetime import datetime, timezone

from fastapi import HTTPException
import httpx
import pytest

from mezan_mcp import ads_decision_sources as sources
from mezan_mcp.ads_decision_profit import product_summary
from mezan_mcp.ads_decision_read import period_for
from tests.test_mezan_mcp_ads_decision import source_order
from tests.test_mezan_mcp_finance_read import h, mongo_uri, records


PERIOD = period_for({"from_date": "2026-12-01", "to_date": "2026-12-03"},
                    datetime(2026, 12, 4, tzinfo=timezone.utc))


def source_orders(owner, count=101):
    return [source_order(user_id=owner, order_number=f"batch-order-{index:03d}",
        order_id=f"native-{index}", order_date="2026-12-02", created_at_utc="2026-12-02T10:00:00Z",
        updated_at="2026-12-03T10:00:00Z", payment_status="paid", payment_verified=True)
        for index in range(count)]


class SavedCursor:
    """Storage boundary only; real source guards, cost readers and reducers run."""
    def __init__(self, rows):
        self.rows = deepcopy(rows)

    def batch_size(self, _value):
        return self

    def max_time_ms(self, _value):
        return self

    def sort(self, key, direction):
        self.rows.sort(key=lambda row: row.get(key, ""), reverse=direction < 0)
        return self

    def limit(self, value):
        self.rows = self.rows[:value]
        return self

    async def to_list(self, length):
        result, self.rows = self.rows[:length], self.rows[length:]
        return result

    async def close(self):
        pass


class SavedCollection:
    def __init__(self, rows):
        self.rows = rows

    def find(self, _query, _projection, **_kwargs):
        return SavedCursor(self.rows)

    async def find_one(self, _query, _projection, **_kwargs):
        return None

    def aggregate(self, _pipeline, **_kwargs):
        return SavedCursor([])


class SavedDatabase:
    def __init__(self, orders):
        self.orders = orders

    def __getitem__(self, name):
        return SavedCollection(self.orders if name == "unified_orders" else [])


@pytest.mark.asyncio
@pytest.mark.parametrize("duplicate_index", [1, 100])
@pytest.mark.parametrize("identity", ["shared-native", 7])
async def test_loader_rejects_canonical_identity_reuse_with_distinct_order_numbers(duplicate_index, identity):
    orders = source_orders("owner", max(101, duplicate_index + 1))
    orders[0]["order_id"] = identity
    orders[duplicate_index]["order_id"] = str(identity)
    db = sources.DecisionDatabase(SavedDatabase(orders), "owner")

    with pytest.raises(HTTPException) as error:
        await sources.load_facts(db, "owner", PERIOD)

    assert error.value.status_code == 409
    assert error.value.detail["code"] == "finance_mcp_decision_duplicate_order_identity"


@pytest.mark.asyncio
async def test_loader_keeps_distinct_native_ids_across_batches_and_costs_unknown():
    orders = source_orders("owner")
    orders[0]["order_id"], orders[-1]["order_id"] = "007", "7"
    db = sources.DecisionDatabase(SavedDatabase(orders), "owner")
    facts, issues = await sources.load_facts(db, "owner", PERIOD)

    assert len(facts) == 101 and len({fact["order_key"] for fact in facts}) == 101
    assert issues == []
    row = product_summary(facts, {"product_id": "p1"})[0]
    assert row["confirmed_orders"] == 101
    assert row["revenue_sar"] == 23230
    assert row["quantity"] == 202
    for key in ("product_cost_sar", "profit_before_ads_sar", "profit_after_ads_sar", "break_even_cpa_sar", "target_cpa_sar"):
        assert row[key] is None
    assert row["complete"] is False


async def native_call(h, tool, arguments):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=h.app), base_url="https://test") as web:
        response = await web.post("/api/ai/mcp", headers={"Authorization": "Bearer synthetic"}, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": tool, "arguments": arguments}})
        assert response.status_code == 200
        return response.json()["result"]


@pytest.mark.asyncio
async def test_native_public_tool_rejects_same_order_id_across_source_batches(h):
    orders = source_orders(h.identity.tenant_id)
    orders[-1]["order_id"] = orders[0]["order_id"]
    await h.db.unified_orders.insert_many(deepcopy(orders))
    before = await records(h.db)

    result = await native_call(h, "mezan_business_profitability", {
        "from_date": "2026-12-01", "to_date": "2026-12-03"})

    assert result["isError"] is True, result
    assert result["structuredContent"]["error"] == "finance_mcp_decision_duplicate_order_identity"
    assert await records(h.db) == before


@pytest.mark.asyncio
async def test_native_public_unique_orders_keep_unproven_costs_null_across_batches(h):
    orders = source_orders(h.identity.tenant_id)
    orders[0]["order_id"], orders[-1]["order_id"] = "007", "7"
    await h.db.unified_orders.insert_many(deepcopy(orders))
    await h.db.mezan_products_v2.insert_one({"user_id": h.identity.tenant_id,
        "salla_product_id": "p1", "mezan_product_id": "mpv2_p1", "sku": "AMS11509", "price": 115})
    before = await records(h.db)

    result = await native_call(h, "mezan_product_profitability", {
        "product_id": "p1", "from_date": "2026-12-01", "to_date": "2026-12-03"})

    assert result["isError"] is False, result
    row = result["structuredContent"]["items"][0]
    assert row["confirmed_orders"] == 101 and row["revenue_sar"] == 23230
    for key in ("product_cost_sar", "profit_before_ads_sar", "profit_after_ads_sar", "break_even_cpa_sar", "target_cpa_sar"):
        assert row[key] is None
    assert row["complete"] is False
    assert await records(h.db) == before
