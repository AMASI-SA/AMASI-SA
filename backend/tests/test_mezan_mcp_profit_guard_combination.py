"""Canonical identity and source-status guards share the same 100+1 read."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from fastapi import HTTPException
import httpx
import pytest

from mezan_mcp import ads_decision_profit as profit
from mezan_mcp import ads_decision_sources as sources
from mezan_mcp.ads_decision_profit import product_summary
from tests.test_mezan_mcp_finance_read import h, mongo_uri, records
from tests.test_mezan_mcp_profit_accuracy import OWNER, PERIOD, native_db, source


CURRENT = "2026-12-26T10:00:00Z"
CONFLICT = "order_status_source_conflict"
DUPLICATE = "finance_mcp_decision_duplicate_order_identity"
DATES = {"from_date": "2026-12-26", "to_date": "2026-12-26"}


@pytest.fixture(scope="session", autouse=True)
def tested_source_identity(record_testsuite_property):
    record_testsuite_property("ads_decision_sources_sha256", hashlib.sha256(Path(sources.__file__).read_bytes()).hexdigest())
    record_testsuite_property("guard_contract", "canonical_identity_and_source_status_in_one_100_plus_1_read")


@pytest.fixture
def observed_facts(monkeypatch):
    """Observe real consumer results; neither guard nor its decision is mocked."""
    original, observed = profit.order_facts, []

    def capture(*args, **kwargs):
        result = original(*args, **kwargs)
        observed.append(deepcopy(result))
        return result

    monkeypatch.setattr(profit, "order_facts", capture)
    return observed


def bind_identity(row, identity):
    row["order_id"] = row["salla_order_id"] = identity
    row["raw_by_source"]["salla_direct"]["id"] = identity


def source_orders(owner, *, conflict=None, conflict_index=100, duplicate=False, identity="shared-native"):
    rows = []
    for index in range(101):
        number, canonical = f"guard-order-{index:03d}", f"native-{index:03d}"
        row = source(number=number, user_id=owner, order_id=canonical, salla_order_id=canonical,
            order_status_slug="completed", payment_status="paid", payment_verified=True,
            last_salla_direct_status_source_updated_at=CURRENT,
            g47_salla_snapshot={"source_updated_at": CURRENT})
        row["raw_by_source"] = {"salla_direct": {"id": canonical, "reference_id": number,
            "date": CURRENT, "updated_at": CURRENT, "status": "completed"}}
        rows.append(row)
    # These remain different canonical strings. Integer 7 and string "7" in
    # the duplicate matrix below represent the same canonical identity.
    bind_identity(rows[0], "007")
    bind_identity(rows[-1], "7")
    if conflict:
        rows[conflict_index]["raw_by_source"]["salla_direct"]["status"] = conflict
    if duplicate:
        bind_identity(rows[0], identity)
        bind_identity(rows[-1], str(identity))
    return rows


async def policy(db, owner, promotion):
    if promotion:
        await db.order_status_policy.insert_many([
            {"user_id": owner, "status": status, "category": "confirmed"}
            for status in ("under_review", "cancelled")])


def assert_conflict_held(fact):
    assert fact["status_category"] == "pending" and fact["confirmed"] is False
    assert fact["profit_before_ads_sar"] is None
    assert fact["order_margin_before_shared_operating_expenses_sar"] is None
    assert "order_not_confirmed" in fact["missing_data"]


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_status", ["under_review", "cancelled"])
@pytest.mark.parametrize("promotion", [False, True])
async def test_loader_unique_101_late_source_conflict_excludes_only_that_order(native_db, raw_status, promotion):
    await native_db.unified_orders.insert_many(source_orders(OWNER, conflict=raw_status))
    await policy(native_db, OWNER, promotion)
    before = await records(native_db)
    facts, issues = await sources.load_facts(sources.DecisionDatabase(native_db, OWNER), OWNER, PERIOD)
    assert len(facts) == 101 and len({fact["order_key"] for fact in facts}) == 101
    assert issues == [CONFLICT]
    assert_conflict_held(facts[-1])
    assert sum(fact["confirmed"] for fact in facts) == 100
    assert all(fact["order_margin_before_shared_operating_expenses_sar"] == 41.1 for fact in facts[:-1])
    product = product_summary(facts, {})[0]
    assert product["all_orders"] == 101 and product["confirmed_orders"] == 100 and product["pending_orders"] == 1
    assert product["revenue_sar"] == 11500 and product["product_cost_sar"] == 4000 and product["quantity"] == 100
    assert product["order_margin_before_shared_operating_expenses_sar"] == 4110
    assert product["profit_before_ads_sar"] is None and product["break_even_cpa_sar"] is None
    assert await records(native_db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_status", ["under_review", "cancelled"])
@pytest.mark.parametrize("identity", ["shared-native", 7])
@pytest.mark.parametrize("promotion", [False, True])
async def test_loader_same_call_holds_conflict_then_rejects_late_duplicate(native_db, observed_facts, raw_status, identity, promotion):
    await native_db.unified_orders.insert_many(source_orders(OWNER, conflict=raw_status,
        conflict_index=0, duplicate=True, identity=identity))
    await policy(native_db, OWNER, promotion)
    before, failure = await records(native_db), None
    try:
        await sources.load_facts(sources.DecisionDatabase(native_db, OWNER), OWNER, PERIOD)
    except HTTPException as error:
        failure = error
    # This proves the status guard ran inside the same attempted read before
    # the canonical duplicate in the second source batch must abort it.
    assert observed_facts
    assert_conflict_held(observed_facts[0])
    assert all(fact["confirmed"] for fact in observed_facts[1:100])
    assert all(fact["order_margin_before_shared_operating_expenses_sar"] == 41.1 for fact in observed_facts[1:100])
    assert failure is not None, "A duplicate canonical order returned a financial result"
    assert failure.status_code == 409 and failure.detail["code"] == DUPLICATE
    assert len(observed_facts) == 100
    assert await records(native_db) == before


@pytest.mark.asyncio
async def test_loader_unique_101_without_conflict_keeps_all_confirmed_native_margins(native_db):
    await native_db.unified_orders.insert_many(source_orders(OWNER))
    facts, issues = await sources.load_facts(sources.DecisionDatabase(native_db, OWNER), OWNER, PERIOD)
    assert len(facts) == 101 and not issues
    assert facts[0]["order_key"] == "007" and facts[-1]["order_key"] == "7"
    assert all(fact["confirmed"] for fact in facts)
    product = product_summary(facts, {})[0]
    assert product["confirmed_orders"] == 101 and product["quantity"] == 101
    assert product["revenue_sar"] == 11615 and product["product_cost_sar"] == 4040
    assert product["order_margin_before_shared_operating_expenses_sar"] == 4151.1
    assert product["profit_before_ads_sar"] is None and product["break_even_cpa_sar"] is None


async def native_call(harness, tool, **arguments):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=harness.app), base_url="https://test") as web:
        response = await web.post("/api/ai/mcp", headers={"Authorization": "Bearer synthetic"}, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}})
        assert response.status_code == 200
        return response.json()["result"]


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_status", ["under_review", "cancelled"])
async def test_public_http_same_call_holds_conflict_then_rejects_cross_batch_duplicate(h, observed_facts, raw_status):
    owner = h.identity.tenant_id
    await h.db.unified_orders.insert_many(source_orders(owner, conflict=raw_status,
        conflict_index=0, duplicate=True))
    await policy(h.db, owner, True)
    before = await records(h.db)
    result = await native_call(h, "mezan_business_profitability", **DATES)
    assert observed_facts
    assert_conflict_held(observed_facts[0])
    assert result["isError"] is True, result
    assert result["structuredContent"]["error"] == DUPLICATE
    assert not {"confirmed_orders", "confirmed_sales_sar", "items"} & result["structuredContent"].keys()
    assert len(observed_facts) == 100
    assert await records(h.db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_status", ["under_review", "cancelled"])
async def test_public_http_unique_101_late_conflict_keeps_fixed_gap_and_unknown_profit(h, observed_facts, raw_status):
    owner = h.identity.tenant_id
    await h.db.unified_orders.insert_many(source_orders(owner, conflict=raw_status))
    await h.db.mezan_products_v2.insert_one({"user_id": owner, "salla_product_id": "product",
        "mezan_product_id": "mpv2_product", "sku": "SYNTHETIC-PROFIT"})
    await policy(h.db, owner, True)
    before = await records(h.db)
    result = await native_call(h, "mezan_product_profitability", product_id="product", **DATES)
    assert result["isError"] is False, result
    payload = result["structuredContent"]
    assert len(observed_facts) == 101
    assert_conflict_held(observed_facts[-1])
    assert payload["source_gaps"] == [CONFLICT] and payload["complete"] is False
    product = payload["items"][0]
    assert product["all_orders"] == 101 and product["confirmed_orders"] == 100 and product["pending_orders"] == 1
    assert product["revenue_sar"] == 11500 and product["quantity"] == 100
    for field in ("product_cost_sar", "profit_before_ads_sar", "profit_after_ads_sar", "break_even_cpa_sar", "target_cpa_sar"):
        assert product[field] is None
    assert payload["read_only"] is True and payload["unknown_is_zero"] is False
    json.dumps(payload, allow_nan=False)
    assert await records(h.db) == before


@pytest.mark.asyncio
async def test_public_http_unique_101_without_conflict_is_not_overexcluded(h):
    owner = h.identity.tenant_id
    await h.db.unified_orders.insert_many(source_orders(owner))
    before = await records(h.db)
    result = await native_call(h, "mezan_business_profitability", **DATES)
    assert result["isError"] is False, result
    payload = result["structuredContent"]
    assert payload["confirmed_orders"] == 101 and payload["pending_orders"] == 0
    assert payload["confirmed_sales_sar"] == 11615 and not payload.get("source_gaps")
    assert payload["contribution_before_ads_sar"] is None and payload["net_profit_sar"] is None
    assert payload["read_only"] is True and await records(h.db) == before
