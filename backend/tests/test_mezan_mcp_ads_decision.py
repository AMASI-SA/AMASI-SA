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
        "payment_fee_status": "actual", "actual_payment_fee": 6, "actual_payment_vat": 0,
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


def test_native_order_margin_exposes_actual_components_without_inventing_other_expenses():
    order = source_order(actual_payment_vat=0.9)
    order["profit_facts"].pop("direct_operating_expenses_complete")
    order["profit_facts"].pop("direct_operating_expenses_sar")
    fact = order_facts(order, costs(), {}, {}, "confirmed")
    # 345 sales -45 explicit sales VAT -135 actual goods -12 shipping
    # -6 imported fee -0.90 explicit fee VAT. Other expenses are not zeroed.
    assert fact["order_margin_before_shared_operating_expenses_sar"] == 146.1
    assert fact["native_order_margin_complete"] is True
    assert fact["payment_fees_sar"] == 6.9
    assert fact["payment_fee_net_sar"] == 6
    assert fact["payment_fee_vat_sar"] == 0.9
    assert fact["profit_before_ads_sar"] is None
    assert fact["direct_operating_expenses_sar"] is None
    assert fact["margin_scope"] == "native_order_margin_ex_explicit_sales_vat_before_unallocated_direct_and_shared_expenses"
    assert fact["margin_source_contract"] == "order_profitability_summary:summarize_order_profitability"
    assert fact["expense_coverage_gaps"] == ["direct_operating_expense_coverage_unproven", "shared_operating_expenses_not_allocated"]
    assert sum(Decimal(str(row["order_margin_before_shared_operating_expenses_sar"])) for row in fact["products"]) == Decimal("146.1")
    # The p1 two-piece line contributes 200 -90 -8 -4.60 =97.40.
    row = product_summary([fact], {"sku": "AMS11509"})[0]
    assert row["order_margin_before_shared_operating_expenses_sar"] == 97.4
    assert row["native_order_margin_complete"] is True
    assert row["profit_before_ads_sar"] is None and row["break_even_cpa_sar"] is None
    assert row["target_cpa_sar"] is None and row["complete"] is False


@pytest.mark.parametrize("vat,expected", [(0, 147), (0.9, 146.1), (None, None)])
def test_imported_actual_fee_requires_explicit_vat_and_deducts_it_once(vat, expected):
    fact = order_facts(source_order(actual_payment_vat=vat), costs(), {}, {}, "confirmed")
    assert fact["order_margin_before_shared_operating_expenses_sar"] == expected
    assert fact["profit_before_ads_sar"] == expected
    if vat is None:
        assert fact["payment_fees_sar"] is None
        assert not fact["native_order_margin_complete"]
        assert "actual_payment_fee_vat_missing" in fact["margin_missing_data"]
        assert product_summary([fact], {})[0]["break_even_cpa_sar"] is None


def test_empty_order_and_explicit_complete_zero_margin_are_different():
    empty = order_facts(source_order(products=[]), [], {}, {}, "confirmed")
    assert empty["order_margin_before_shared_operating_expenses_sar"] is None
    assert empty["native_order_margin_complete"] is False
    assert product_summary([empty], {}) == []
    order = source_order(total_amount=153, total_amount_sar=153, tax=0)
    order["profit_facts"]["revenue_sar"] = 153
    fact = order_facts(order, costs(), {}, {}, "confirmed")
    assert fact["order_margin_before_shared_operating_expenses_sar"] == 0
    assert fact["native_order_margin_complete"] is True


@pytest.mark.parametrize("changed", ["missing_sales_vat", "missing_actual_fee_vat", "missing_shipping", "expected_product", "pending", "refund"])
def test_narrow_margin_keeps_each_required_native_component_unknown(changed):
    order, lines, category = source_order(), costs(), "confirmed"
    if changed == "missing_sales_vat": order["tax"] = None
    elif changed == "missing_actual_fee_vat": order.pop("actual_payment_vat")
    elif changed == "missing_shipping": order["profit_facts"].pop("shipping_sar")
    elif changed == "expected_product": lines[0]["cost_stage"] = "expected"
    elif changed == "pending": category = "pending"
    else: order["actual_partial_refund_amount"] = 10
    fact = order_facts(order, lines, {}, {}, category)
    assert fact["order_margin_before_shared_operating_expenses_sar"] is None
    assert fact["native_order_margin_complete"] is False
    assert fact["profit_before_ads_sar"] is None


def test_order_projection_retains_native_actual_fee_vat():
    from mezan_mcp.ads_decision_sources import ORDER_PROJECTION
    assert ORDER_PROJECTION["actual_payment_vat"] == 1


def test_actual_fee_net_and_vat_reconcile_on_each_line_at_halalla_precision():
    fact = order_facts(source_order(actual_payment_fee=0.01, actual_payment_vat=0.01), costs(), {}, {}, "confirmed")
    assert fact["payment_fees_sar"] == 0.02
    assert sum(Decimal(str(row["payment_fees_sar"])) for row in fact["products"]) == Decimal(".02")
    for row in fact["products"]:
        assert Decimal(str(row["payment_fees_sar"])) == Decimal(str(row["payment_fee_net_sar"])) + Decimal(str(row["payment_fee_vat_sar"]))
    assert sum(Decimal(str(row["order_margin_before_shared_operating_expenses_sar"])) for row in fact["products"]) == Decimal("152.98")
    assert fact["order_margin_before_shared_operating_expenses_sar"] == 152.98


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
    assert row["product_cost_sar"] == 90
    assert row["profit_before_ads_sar"] is None
    assert row["break_even_cpa_sar"] is None
    assert row["order_margin_before_shared_operating_expenses_sar"] is None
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


@pytest.mark.asyncio
async def test_business_exposes_native_order_margin_without_promoting_unknown_final_profit(h, monkeypatch):
    from mezan_mcp import ads_decision_marketing
    from mezan_mcp.ads_decision_reports import business_profitability
    from mezan_mcp.ads_decision_sources import DecisionDatabase
    from tests.test_mezan_mcp_finance_read import records
    order = source_order()
    order["profit_facts"].pop("direct_operating_expenses_complete")
    order["profit_facts"].pop("direct_operating_expenses_sar")
    fact = order_facts(order, costs(), {}, {}, "confirmed")
    async def saved_spend(db, owner, period, **kwargs):
        return {"total_spend_sar": 30, "complete": True}
    monkeypatch.setattr(ads_decision_marketing, "spend_for_period", saved_spend)
    before = await records(h.db)
    result = await business_profitability(DecisionDatabase(h.db, h.identity.tenant_id), h.identity.tenant_id,
        decision.period_for({"from_date": "2026-12-01", "to_date": "2026-12-03"}), [fact], h.identity.scopes)
    # 345 -45 VAT -135 actual products -12 historical shipping -6 fee =147.
    assert result["order_margin_before_shared_operating_expenses_sar"] == 147
    assert result["order_margin_after_ads_before_unallocated_expenses_sar"] == 117
    assert result["native_order_margin_complete"] is True
    assert result["contribution_before_ads_sar"] is None
    assert result["net_profit_sar"] is None and result["complete"] is False
    assert result["daily_break_even_sales_before_ads_sar"] is None
    assert result["expense_coverage_gaps"]
    assert await records(h.db) == before


@pytest.mark.asyncio
async def test_validated_raw_salla_creation_time_survives_hydration_for_period_partition(h):
    from mezan_mcp.ads_decision_sources import DecisionDatabase, load_facts
    from tests.test_mezan_mcp_finance_read import records
    owner = h.identity.tenant_id
    await h.db.unified_orders.insert_one(source_order(user_id=owner, order_date="2026-12-02",
        raw_by_source={"salla_direct": {"date": "2026-12-02T10:00:00Z"}}))
    before = await records(h.db)
    facts, issues = await load_facts(DecisionDatabase(h.db, owner), owner,
        decision.period_for({"from_date": "2026-12-02", "to_date": "2026-12-02"}))
    assert len(facts) == 1 and not issues
    assert datetime.fromisoformat(facts[0]["order_created_at"]) == datetime(2026, 12, 2, 10, tzinfo=timezone.utc)
    assert await records(h.db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("inventory_enabled", [False, True])
async def test_executive_public_tool_uses_one_order_scan_for_all_periods_and_keeps_stock_gaps(h, monkeypatch, inventory_enabled):
    import httpx
    from motor.motor_asyncio import AsyncIOMotorCollection
    from tests.test_mezan_mcp_finance_read import records
    owner = h.identity.tenant_id
    clock = datetime(2026, 12, 26, 12, tzinfo=timezone.utc)
    period_for = decision.period_for
    monkeypatch.setattr(decision, "period_for", lambda args, now=None: period_for(args, now or clock))
    monkeypatch.setenv("MEZAN_MCP_INVENTORY_READ_ENABLED", str(inventory_enabled).lower())
    await h.db.unified_orders.insert_many([
        source_order(user_id=owner, order_number="today", order_id="native-today", order_date="2026-12-26", created_at_utc="2026-12-25T21:00:00Z"),
        source_order(user_id=owner, order_number="yesterday", order_id="native-yesterday", order_date="2026-12-25", created_at_utc="2026-12-25T20:59:00Z", total_amount=230, total_amount_sar=230, tax=30),
        source_order(user_id=owner, order_number="earlier", order_id="native-earlier", order_date="2026-12-01", created_at_utc="2026-12-01T10:00:00Z", total_amount=115, total_amount_sar=115, tax=15),
        source_order(user_id=owner, order_number="outside", order_id="native-outside", order_date="2026-11-30", created_at_utc="2026-11-30T18:00:00Z", total_amount=999, total_amount_sar=999),
    ])
    before = await records(h.db)
    find = AsyncIOMotorCollection.find
    scans = []
    def tracked_find(collection, *args, **kwargs):
        if collection.name == "unified_orders" and collection.database.name == h.db.name:
            scans.append(args[0])
        return find(collection, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "find", tracked_find)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=h.app), base_url="https://test") as client:
        result = (await client.post("/api/ai/mcp", headers={"Authorization": "Bearer synthetic"}, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": "mezan_ai_executive_dashboard", "arguments": {},
            },
        })).json()["result"]
    assert result["isError"] is False, result
    payload = result["structuredContent"]
    assert len(scans) == 1
    assert payload["financials"]["today"]["confirmed_sales_sar"] == 345
    assert payload["financials"]["yesterday"]["confirmed_sales_sar"] == 230
    assert payload["financials"]["month_to_date"]["confirmed_sales_sar"] == 690
    assert payload["financials"]["month_to_date"]["confirmed_orders"] == 3
    assert payload["financials"]["month_to_date"]["net_profit_sar"] is None
    assert payload["inventory"]["snapshot_complete"] is False
    assert payload["scale_eligible_campaigns"] == []
    assert payload["data_completeness"]["complete"] is False
    assert payload["read_only"] is True and payload["provider_writes"] is False
    monkeypatch.setattr(AsyncIOMotorCollection, "find", find)
    assert await records(h.db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("index_date", [{}, {"order_date": None}, {"order_date": "invalid"},
    {"order_date": "2026-01-01", "order_date_inferred": True},
    {"order_date": "2026-01-01", "order_date_inferred": False}])
async def test_missing_or_guessed_index_date_cannot_certify_zero_sales(h, monkeypatch, index_date):
    import httpx
    from tests.test_mezan_mcp_finance_read import records
    clock = datetime(2026, 12, 26, 12, tzinfo=timezone.utc)
    period_for = decision.period_for
    monkeypatch.setattr(decision, "period_for", lambda args, now=None: period_for(args, now or clock))
    await h.db.unified_orders.insert_one(source_order(user_id=h.identity.tenant_id,
        created_at_utc="2026-12-26T10:00:00Z", **index_date))
    before = await records(h.db)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=h.app), base_url="https://test") as client:
        result = (await client.post("/api/ai/mcp", headers={"Authorization": "Bearer synthetic"}, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": "mezan_ai_executive_dashboard", "arguments": {},
            },
        })).json()["result"]
    assert result["isError"] is False, result
    today = result["structuredContent"]["financials"]["today"]
    assert today["confirmed_sales_sar"] == 345 and today["confirmed_orders"] == 1
    assert today["cohort_complete"] is True
    assert await records(h.db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("created", [datetime(2026, 12, 26, 10, tzinfo=timezone.utc),
    {"date": "2026-12-26 13:00:00", "timezone": "Asia/Riyadh"}])
async def test_native_bson_and_salla_timezone_creation_find_orders_with_older_index_date(h, created):
    from mezan_mcp.ads_decision_sources import DecisionDatabase, load_facts
    owner = h.identity.tenant_id
    native_time = created if isinstance(created, datetime) else None
    await h.db.unified_orders.insert_one(source_order(user_id=owner, order_date="2026-01-01",
        created_at_utc=native_time, raw_by_source={"salla_direct": {"date": created}}))
    facts, issues = await load_facts(DecisionDatabase(h.db, owner), owner,
        decision.period_for({"from_date": "2026-12-26", "to_date": "2026-12-26"}))
    assert len(facts) == 1 and not issues
    assert datetime.fromisoformat(facts[0]["order_created_at"]) == datetime(2026, 12, 26, 10, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_public_order_margin_uses_native_confirmed_shipping_and_accepted_fee_proof(h, monkeypatch):
    import json
    import httpx
    from copy import deepcopy
    from mezan_mcp.security import Principal
    from order_cost_authority import line_fingerprint
    from tests.test_mezan_mcp_ads_order_cost_evidence import native_state, current_order
    from tests.test_mezan_mcp_finance_read import records
    state = native_state()
    owner = state["owner_id"]
    await h.db.users.insert_one({"id": owner, "role": "owner"})
    await h.db.operational_balance_states_v1.insert_one(state)
    binding = {**h.binding, "tenant_id": owner, "actor_id": owner}
    monkeypatch.setenv("MEZAN_MCP_FINANCE_OWNER_BINDING", json.dumps(binding))
    h.identity = Principal(h.identity.subject, owner, h.identity.scopes)
    order = current_order()
    order.update(payment_status="paid", paid_amount=100, remaining_amount=0, payment_verified=True,
        products=[{"id": "native-line", "product_id": "p1", "sku": "AMS10011", "quantity": 1, "total_price": 100}])
    await h.db.unified_orders.insert_one(deepcopy(order))
    item = order["products"][0]
    cost = {**costs()[0], "line_total": 40, "base_total": 40, "product_components_total": 0, "selected_options_total": 0}
    await h.db.mezan_order_item_cost_snapshots_v2.insert_one({"user_id": owner, "order_number": order["order_number"],
        "order_item_id": item["id"], "product_id": item["product_id"], "quantity": 1,
        "line_fingerprint": line_fingerprint(item), "cost": cost})
    before = await records(h.db)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=h.app), base_url="https://test") as client:
        result = (await client.post("/api/ai/mcp", headers={"Authorization": "Bearer synthetic"}, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": "mezan_order_profitability", "arguments": {"order_number": order["order_number"]},
            },
        })).json()["result"]
    assert result["isError"] is False, result
    payload = result["structuredContent"]
    assert payload["shipping_cost_sar"] == 12
    assert payload["payment_fee_net_sar"] == 7 and payload["payment_fee_vat_sar"] == 1.05
    assert payload["payment_fees_sar"] == 8.05
    assert payload["order_margin_before_shared_operating_expenses_sar"] == 39.95
    assert payload["profit_before_ads_sar"] is None and payload["complete"] is False
    assert payload["products"][0]["native_order_margin_complete"] is True
    assert await records(h.db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("generation_race", [False, True])
async def test_public_mcp_uses_automatic_selected_charges_for_28mib_source_and_fences_generation(mongo_uri, monkeypatch, generation_race):
    from copy import deepcopy
    from types import SimpleNamespace
    import httpx
    from fastapi import FastAPI
    from motor.motor_asyncio import AsyncIOMotorCollection
    from order_cost_authority import line_fingerprint
    from operational_balance_archive import compact_financial_snapshot, SNAPSHOT
    import operational_order_charge_export as charge
    import tests.test_operational_order_charge_export as producer
    from tests.test_mezan_mcp_ads_order_cost_evidence import native_state, current_order
    from tests.test_mezan_mcp_finance_read import records
    from mezan_mcp import ads_order_cost_evidence as evidence
    from mezan_mcp.gateway import make_mezan_mcp_router

    state = native_state()
    state["engine"]["facts"]["unrelated-private-history"] = {"padding": "x" * (28 * 1024 * 1024)}
    stored = compact_financial_snapshot(state, 16 * 1024 * 1024)
    monkeypatch.setattr(producer, "native_state", lambda: deepcopy(stored))
    # Automatic mode executes the real ordinary job, canonical finance export
    # and post-ready charge publisher. This test never captures/publishes one.
    generator = producer.h.__wrapped__(mongo_uri, monkeypatch, SimpleNamespace(param="automatic"))
    native = await anext(generator)
    try:
        db, capture, principal = native
        owner = state["owner_id"]
        ready = await db[evidence.FINANCE_MODELS].find_one({"_id": owner})
        model = await db[charge.MODELS].find_one({"_id": owner})
        assert model["generation"] == ready["native_report_generation"] == capture.generation
        assert len(capture.state["engine"]["facts"]["unrelated-private-history"]["padding"]) == 28 * 1024 * 1024
        order = current_order()
        order.update(payment_status="paid", paid_amount=100, remaining_amount=0, payment_verified=True,
            products=[{"id": "native-line", "product_id": "p1", "sku": "AMS10011", "quantity": 1, "total_price": 100}])
        await db.unified_orders.insert_one(deepcopy(order))
        await db.mezan_products_v2.insert_one({"user_id": owner, "salla_product_id": "p1", "mezan_product_id": "mpv2_p1",
            "sku": "AMS10011", "price": 100})
        item = order["products"][0]
        cost = {**costs()[0], "line_total": 40, "base_total": 40, "product_components_total": 0, "selected_options_total": 0}
        await db.mezan_order_item_cost_snapshots_v2.insert_one({"user_id": owner, "order_number": order["order_number"],
            "order_item_id": item["id"], "product_id": item["product_id"], "quantity": 1,
            "line_fingerprint": line_fingerprint(item), "cost": cost})
        app = FastAPI()
        async def auth(_request):
            return principal
        app.include_router(make_mezan_mcp_router(db, auth_dependency=auth))
        before = await records(db)
        calls = []
        reader = evidence.load_native_order_cost_evidence
        async def tracked_reader(*args, **kwargs):
            assert kwargs["release"] == kwargs["shared_budget"].release == producer.RELEASE
            calls.append(kwargs["release"])
            return await reader(*args, **kwargs)
        monkeypatch.setattr(evidence, "load_native_order_cost_evidence", tracked_reader)
        async def no_root(*args, **kwargs):
            raise AssertionError("Public MCP attempted to reload the 28MiB native root")
        monkeypatch.setattr(evidence, "_state", no_root)
        selected = charge.read_selected
        async def selected_then_changed(*args, **kwargs):
            result = await selected(*args, **kwargs)
            if generation_race:
                await db[evidence.FINANCE_MODELS].update_one({"_id": owner}, {"$set": {"native_report_generation": "f" * 32}})
            return result
        monkeypatch.setattr(charge, "read_selected", selected_then_changed)
        find = AsyncIOMotorCollection.find
        def bounded_find(collection, query=None, projection=None, *args, **kwargs):
            if collection.database.name == db.name and collection.name == evidence.STATES:
                assert projection is not None and not projection.get(SNAPSHOT) and not projection.get("engine.facts")
            return find(collection, query, projection, *args, **kwargs)
        monkeypatch.setattr(AsyncIOMotorCollection, "find", bounded_find)
        request = httpx.AsyncClient.request
        async def local_transport_only(client, *args, **kwargs):
            assert isinstance(client._transport, httpx.ASGITransport), "Public decision attempted provider HTTP I/O"
            return await request(client, *args, **kwargs)
        monkeypatch.setattr(httpx.AsyncClient, "request", local_transport_only)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
            response = (await client.post("/api/ai/mcp", headers={"Authorization": "Bearer synthetic"}, json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                    "name": "mezan_product_profitability", "arguments": {"sku": "AMS10011", "from_date": "2026-11-01", "to_date": "2026-11-01"},
                },
            })).json()["result"]
        assert response["isError"] is False, response
        payload = response["structuredContent"]
        assert calls == [producer.RELEASE] and payload["release"] == producer.RELEASE
        assert len(payload["items"]) == 1
        row = payload["items"][0]
        assert row["order_margin_before_shared_operating_expenses_sar"] == (None if generation_race else 39.95)
        assert row["native_order_margin_complete"] is (not generation_race)
        assert row["profit_before_ads_sar"] is None and row["profit_after_ads_sar"] is None
        assert row["break_even_cpa_sar"] is None and row["target_cpa_sar"] is None
        assert row["complete"] is False and payload["complete"] is False and payload["read_only"] is True
        assert row["product_cost_sar"] == 40
        sources = {source["source"] for source in payload["sources"]}
        assert {charge.MODELS, charge.PAGES, evidence.FINANCE_MODELS} <= sources
        assert payload["read_budget"]["bytes"] < 100000
        assert payload["source_consistency"].startswith("native_mongo_read_only_snapshot")
        assert "unrelated-private-history" not in str(payload) and "source_event_keys" not in str(payload)
        monkeypatch.setattr(AsyncIOMotorCollection, "find", find)
        expected = deepcopy(before)
        if generation_race:
            for record in expected[evidence.FINANCE_MODELS]:
                if record["_id"] == owner:
                    record["native_report_generation"] = "f" * 32
        assert await records(db) == expected
    finally:
        await generator.aclose()
