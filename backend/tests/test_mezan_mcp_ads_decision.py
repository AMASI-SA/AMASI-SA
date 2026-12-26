"""Read-only decision contract, independently calculated order allocation cases."""
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from mezan_mcp import ads_decision_read as decision
from mezan_mcp.ads_decision_profit import order_facts, product_summary
from tests.test_mezan_mcp_finance_read import h, mongo_uri  # real disposable Mongo/OAuth harness


def test_eight_tools_inherit_finance_read_scope(monkeypatch):
    from mezan_mcp.gateway import tool_descriptors
    monkeypatch.setenv("MEZAN_MCP_FINANCE_READ_ENABLED", "true")
    tools = {tool["name"]: tool for tool in tool_descriptors()}
    assert decision.NAMES <= tools.keys()
    assert len(decision.NAMES) == 8
    for name in decision.NAMES:
        assert tools[name]["annotations"]["readOnlyHint"] is True
        assert tools[name]["annotations"]["destructiveHint"] is False
        assert "mezan:finance:read" in tools[name]["securitySchemes"][0]["scopes"]


def test_riyadh_period_is_half_open_and_comparison_equal_length():
    now = datetime(2026, 12, 26, 21, 20, tzinfo=timezone.utc)
    period = decision.period_for({"from_date": "2026-12-01", "to_date": "2026-12-07"}, now)
    assert period["start"].isoformat() == "2026-12-01T00:00:00+03:00"
    assert period["end"].isoformat() == "2026-12-08T00:00:00+03:00"
    previous = decision.previous_period(period)
    assert previous["end"] == period["start"]
    assert previous["end"] - previous["start"] == period["end"] - period["start"]
    assert decision.period_for({}, now)["from_date"] == "2026-12-27"
    with pytest.raises(ValueError):
        decision.period_for({"from_date": "2026-12-27", "to_date": "2026-12-26"}, now)


def source_order(**changes):
    return {"order_number": "sample-order", "order_id": "native-order", "order_status": "completed",
        "currency": "SAR", "original_currency": "SAR", "total_amount": 345,
        "total_amount_sar": 345, "tax": 45, "discount": 15,
        "payment_fee_status": "actual", "actual_payment_fee": 6,
        "profit_facts": {"known": True, "revenue_sar": 345, "net_profit_sar": 147,
            "shipping_sar": 12, "fees_sar": 6, "direct_operating_expenses_complete": True,
            "direct_operating_expenses_sar": 0, "source_contract": "mezan_order_profit_fact"},
        "shipping_cost": 12, "raw_by_source": {"salla_direct": {"amounts": {"shipping": {"amount": 0}}}},
        "products": [{"id": "line-1", "product_id": "p1", "sku": "AMS11509", "variant_id": "small", "quantity": 2, "total_price": 230},
                     {"id": "line-2", "product_id": "p2", "sku": "AMS13367", "quantity": 1, "total_price": 115}],
        **changes}


def costs():
    return [{"historical_cost_verified": True, "mezan_cost_complete": True, "calculation_cost_available": True,
             "line_total": 90, "base_total": 70, "product_components_total": 10, "selected_options_total": 10,
             "cost_authority": "order_snapshot", "cost_stage": "actual"},
            {"historical_cost_verified": True, "mezan_cost_complete": True, "calculation_cost_available": True,
             "line_total": 45, "base_total": 30, "product_components_total": 15, "selected_options_total": 0,
             "cost_authority": "bundle_snapshot", "cost_stage": "actual"}]


def test_multiline_quantity_discount_vat_and_shared_costs_reconcile_once():
    # 345 inclusive VAT -45 VAT -135 complete line cost -12 shipping -6 actual fee =147.
    fact = order_facts(source_order(), costs(), {"shipping_companies": []}, {}, "confirmed")
    assert fact["profit_before_ads_sar"] == 147
    assert sum(Decimal(str(row["revenue_sar"])) for row in fact["products"]) == Decimal("345")
    assert sum(Decimal(str(row["profit_before_ads_sar"])) for row in fact["products"]) == Decimal("147")
    assert fact["products"][0]["supplier_cost_sar"] == 70  # already a whole-line quantity cost
    assert fact["products"][0]["sale_price_after_tax_sar"] == 115
    assert fact["products"][0]["sale_price_before_tax_sar"] == 100
    assert fact["products"][0]["discount_sar"] == 10


@pytest.mark.parametrize("field", ["historical_cost_verified", "mezan_cost_complete", "calculation_cost_available"])
def test_missing_or_current_estimate_cost_cannot_be_zero_or_actual_profit(field):
    missing = costs()
    missing[0][field] = False
    missing[0]["line_total"] = 0
    fact = order_facts(source_order(), missing, {}, {}, "confirmed")
    assert fact["product_cost_sar"] is None
    assert fact["profit_before_ads_sar"] is None
    assert fact["products"][0]["product_cost_sar"] is None
    assert fact["products"][1]["product_cost_sar"] == 45


@pytest.mark.parametrize("status", ["pending", "cancelled", "refunded"])
def test_pending_cancelled_refunded_never_prove_confirmed_profit(status):
    fact = order_facts(source_order(), costs(), {}, {}, status)
    assert fact["confirmed"] is False
    assert fact["profit_before_ads_sar"] is None
    assert fact["products"][0]["profit_before_ads_sar"] is None


def test_missing_vat_or_refund_reconciliation_blocks_profit():
    assert order_facts(source_order(tax=None), costs(), {}, {}, "confirmed")["profit_before_ads_sar"] is None
    assert order_facts(source_order(actual_partial_refund_amount=10), costs(), {}, {}, "confirmed")["profit_before_ads_sar"] is None


def test_advertising_allocation_must_match_current_order_revenue():
    fact = order_facts(source_order(mezan_profit={"known": True, "revenue_sar": 344, "net_profit_sar": 10,
         "allocated_ad_spend_sar": 30}), costs(), {}, {}, "confirmed")
    assert fact["advertising_cost_sar"] is None
    assert fact["profit_after_ads_sar"] is None


def test_today_shipping_and_payment_settings_never_reprice_historical_orders():
    fact = order_facts(source_order(profit_facts=None, payment_fee_status=None, shipping_company="Carrier"),
        costs(), {"payment_methods": [{"name": "card", "fee_percent": 0}]}, {"Carrier": {"cost_per_order": 0}}, "confirmed")
    assert fact["shipping_cost_sar"] is None
    assert fact["payment_fees_sar"] is None
    assert fact["profit_before_ads_sar"] is None
    assert product_summary([fact], {})[0]["break_even_cpa_sar"] is None


def test_expected_historical_supplier_cost_is_not_realized_profit():
    expected = costs()
    expected[0]["cost_stage"] = "expected"
    fact = order_facts(source_order(), expected, {}, {}, "confirmed")
    row = product_summary([fact], {"sku": "AMS11509"})[0]
    assert row["historical_expected_product_cost_sar"] == 90
    assert row["product_cost_sar"] is None
    assert row["profit_before_ads_sar"] is None and row["break_even_cpa_sar"] is None
    assert row["complete"] is False


def test_unlinked_direct_operating_expense_cannot_be_silently_zero():
    order = source_order()
    order["profit_facts"].pop("direct_operating_expenses_complete")
    fact = order_facts(order, costs(), {}, {}, "confirmed")
    assert fact["direct_operating_expenses_sar"] is None
    assert fact["profit_before_ads_sar"] is None
    assert product_summary([fact], {})[0]["break_even_cpa_sar"] is None


def test_scale_candidates_require_all_account_and_variant_stock_proof():
    from mezan_mcp.ads_decision_reports import scale_readiness
    campaigns = {"complete": True, "items": [{"complete": True, "eligible_to_scale": True, "campaign_id": "c",
        "purchased_products": [{"product_id": "p1", "variant_id": "small", "quantity": 2}]}]}
    inventory = {"snapshot_complete": True, "items": [{"product_id": "p1", "variant_id": "small", "available": 5,
        "complete": True, "made_to_order": False}]}
    budget = {"complete": True, "remaining_sar": 1000, "alerts": [], "budgets": {"complete": True, "items": [{"current": True}]}}
    products = [{"salla_product_id": "p1", "mezan_product_id": "mpv2_p1"}]
    assert scale_readiness(campaigns, inventory, budget, products)[0]["campaign_id"] == "c"
    inventory["items"][0]["variant_id"] = "large"
    assert scale_readiness(campaigns, inventory, budget, products) == []
    inventory["items"][0]["variant_id"] = "small"
    budget["complete"] = False
    assert scale_readiness(campaigns, inventory, budget, products) == []


def test_break_even_and_target_cpa_use_order_count_not_quantity():
    fact = order_facts(source_order(), costs(), {}, {}, "confirmed")
    row = product_summary([fact], {"sku": "AMS11509", "target_profit_per_order_sar": 20})[0]
    assert row["confirmed_orders"] == 1
    assert row["quantity"] == 2
    assert row["break_even_cpa_sar"] == 98
    assert row["target_cpa_sar"] == 78
    assert row["profit_after_ads_sar"] is None


def test_product_id_alias_does_not_expose_other_products_in_same_basket():
    fact = order_facts(source_order(), costs(), {}, {}, "confirmed")
    rows = decision.product_rows([fact], {"product_id": "mpv2_p1"}, [
        {"salla_product_id": "p1", "mezan_product_id": "mpv2_p1", "sku": "AMS11509"}])
    assert [row["product_id"] for row in rows] == ["p1"]
    assert rows[0]["profit_before_ads_sar"] == 98


@pytest.mark.asyncio
async def test_product_tool_real_cost_authority_and_no_source_writes(h):
    from order_cost_authority import line_fingerprint
    owner = h.identity.tenant_id
    order = source_order(user_id=owner, order_date="2026-12-02", created_at_utc="2026-12-02T10:00:00+00:00",
        updated_at="2026-12-03T10:00:00+00:00", customer_name="private person", customer_phone="0551234567")
    await h.db.unified_orders.insert_one(order)
    await h.db.mezan_products_v2.insert_many([
        {"user_id": owner, "salla_product_id": "p1", "mezan_product_id": "mpv2_p1", "sku": "AMS11509", "name": "هودي", "price": 115},
        {"user_id": "foreign-owner", "salla_product_id": "foreign", "sku": "AMS11509", "price": 999}])
    for item, cost in zip(order["products"], costs()):
        await h.db.mezan_order_item_cost_snapshots_v2.insert_one({"user_id": owner, "order_number": order["order_number"],
            "order_item_id": item["id"], "product_id": item["product_id"], "quantity": item["quantity"],
            "line_fingerprint": line_fingerprint(item), "cost": cost})
    before = sorted(await h.db.list_collection_names())
    import httpx
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=h.app), base_url="https://test") as client:
        response = (await client.post("/api/ai/mcp", headers={"Authorization": "Bearer synthetic"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "mezan_product_profitability",
            "arguments": {"sku": "AMS11509", "from_date": "2026-12-01", "to_date": "2026-12-03"}}})).json()
    assert response["result"]["isError"] is False, response
    payload = response["result"]["structuredContent"]
    assert len(payload["items"]) == 1
    row = payload["items"][0]
    assert row["profit_before_ads_sar"] == 98
    assert row["break_even_cpa_sar"] == 98
    assert payload["read_only"] is True and payload["source_consistency"].startswith("native_mongo_read_only_snapshot")
    assert "private person" not in str(payload) and "0551234567" not in str(payload)
    assert sorted(await h.db.list_collection_names()) == before
    assert await h.db.unified_orders.count_documents({}) == 1
    assert await h.db.mezan_order_item_cost_snapshots_v2.count_documents({}) == 2


@pytest.mark.asyncio
async def test_read_database_rejects_mutation_cross_tenant_and_write_pipelines(h):
    from fastapi import HTTPException
    from mezan_mcp.ads_decision_sources import DecisionDatabase
    db = DecisionDatabase(h.db, h.identity.tenant_id)
    with pytest.raises(HTTPException):
        db["unified_orders"].find({"user_id": "foreign"})
    with pytest.raises(HTTPException):
        db["users"].find({"user_id": h.identity.tenant_id})
    with pytest.raises(AttributeError):
        await db["unified_orders"].update_one({}, {"$set": {"total_amount": 0}})
    with pytest.raises(HTTPException):
        db["unified_orders"].aggregate([{"$match": {"user_id": h.identity.tenant_id}}, {"$merge": "unified_orders"}])
    await h.db.operating_rentals.insert_many([{"user_id": h.identity.tenant_id, "annual_amount": 100} for _ in range(3)])
    with pytest.raises(HTTPException) as overflow:
        await db["operating_rentals"].find({"user_id": h.identity.tenant_id}).to_list(2)
    assert overflow.value.detail["code"] == "finance_mcp_decision_native_source_rows_truncated"
