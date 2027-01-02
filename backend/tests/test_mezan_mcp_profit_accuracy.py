"""Synthetic profitability regressions; no provider, production, or write gateway."""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from mongomock_motor import AsyncMongoMockClient

from mezan_mcp.ads_decision_profit import order_facts, product_summary
from mezan_mcp.ads_decision_sources import DecisionDatabase, load_facts


OWNER = "profit-accuracy-test-owner"
PERIOD = {"start": datetime(2026, 12, 25, 21, tzinfo=timezone.utc),
          "end": datetime(2026, 12, 26, 21, tzinfo=timezone.utc),
          "now": datetime(2026, 12, 27, 12, tzinfo=timezone.utc),
          "from_date": "2026-12-26", "to_date": "2026-12-26"}
SCOPES = frozenset({"mezan:finance:read"})


def source(number="confirmed", status="completed", **changes):
    return {"user_id": OWNER, "order_number": number, "order_id": "native-" + number,
        "order_status": status, "payment_method": "card", "payment_status": "paid",
        "order_date": "2026-12-26", "created_at_utc": "2026-12-26T10:00:00Z",
        "currency": "SAR", "original_currency": "SAR", "total_amount": 115,
        "total_amount_sar": 115, "tax": 15, "discount": 0,
        "payment_fee_status": "actual", "actual_payment_fee": 6, "actual_payment_vat": .9,
        "profit_facts": {"known": True, "revenue_sar": 115, "net_profit_sar": 999, "shipping_sar": 12,
            "fees_sar": 6.9, "direct_operating_expenses_complete": True,
            "direct_operating_expenses_sar": 5},
        "products": [{"id": "line", "product_id": "product", "sku": "SYNTHETIC-PROFIT",
            "quantity": 1, "total_price": 115}], **changes}


def actual_cost(**changes):
    return {"historical_cost_verified": True, "mezan_cost_complete": True,
        "calculation_cost_available": True, "cost_stage": "actual", "cost_authority": "order_snapshot",
        "line_total": 40, "base_total": 30, "product_components_total": 7,
        "selected_options_total": 3,
        "components_detail": [{"kind": "packaging", "total_cost": 4},
            {"kind": "resource", "total_cost": 3}], **changes}


def qualified_costs():
    return {"source_revision": {"owner_id": OWNER, "revision": 7, "status": "active"}, "gaps": [],
        "shipping": {"complete": True, "source": "accounting_shipping_native:verified_unreversed_journal",
            "amount_sar": "12.00", "known_subtotal_sar": "12.00", "expense_net_sar": "12.00",
            "input_vat_sar": "1.80", "gross_payable_sar": "13.80", "gaps": []},
        "payment": {"complete": True, "source": "dashboard_operational_statement_fees:accepted_actual_events",
            "amount_sar": "6.90", "known_subtotal_sar": "6.90", "fee_net_sar": "6.00",
            "fee_vat_sar": "0.90", "gaps": []}}


@pytest.fixture
def native_db(monkeypatch):
    """Real query/projection over synthetic Mongo rows; stub only proof loading."""
    from mezan_mcp import ads_order_cost_evidence
    import order_cost_authority
    from mezan_attribution_order_ledger import _order_key

    client = AsyncMongoMockClient()
    db = client["profit_accuracy_tests"]

    async def charge_reader(_db, owner, orders, **kwargs):
        assert owner == OWNER
        return {"orders": {_order_key(row): qualified_costs() for row in orders}}

    async def snapshot_reader(_db, owner, orders, **kwargs):
        assert owner == OWNER
        return {"lines": {(row["order_number"], order_cost_authority.line_id(item)):
                {"product_id": item["product_id"], "quantity": item["quantity"], "cost": actual_cost()}
                for row in orders for item in row["products"]}, "composite_products": set()}

    monkeypatch.setattr(ads_order_cost_evidence, "load_native_order_cost_evidence", charge_reader)
    monkeypatch.setattr(order_cost_authority, "load_order_cost_authority", snapshot_reader)
    return db


async def loaded(db, rows, policies=()):
    await db.unified_orders.insert_many(deepcopy(rows))
    if policies:
        await db.order_status_policy.insert_many([
            {"user_id": OWNER, "status": status, "category": category} for status, category in policies])
    async def records():
        return {name: await db[name].find().sort("_id", 1).to_list(None) for name in await db.list_collection_names()}
    before = await records()
    facts, issues = await load_facts(DecisionDatabase(db, OWNER), OWNER, PERIOD)
    assert not issues
    assert await records() == before
    return facts


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["in_review", "under_review", "awaiting_review", "pending_review",
    "بانتظار المراجعة", "بإنتظار المراجعة", "قيد المراجعة", "pending", "processing", "shipping"])
async def test_review_and_in_progress_status_cannot_be_promoted_by_saved_confirmed_policy(native_db, status):
    facts = await loaded(native_db, [source(status=status)], [(status, "confirmed")])
    assert facts[0]["status_category"] == "pending"
    assert facts[0]["confirmed"] is False
    assert facts[0]["profit_before_ads_sar"] is None
    assert facts[0]["order_margin_before_shared_operating_expenses_sar"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [None, "", "\\N", "__none__"])
async def test_missing_status_cannot_be_promoted_by_saved_confirmed_policy(native_db, status):
    policy_status = status if status else "__none__"
    facts = await loaded(native_db, [source(status=status)], [(policy_status, "confirmed")])
    assert facts[0]["status_category"] == "pending" and facts[0]["confirmed"] is False
    assert facts[0]["order_margin_before_shared_operating_expenses_sar"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status,expected", [("cancelled", "cancelled"), ("ملغية", "cancelled"),
    ("refunded", "refunded"), ("مسترجع", "refunded")])
@pytest.mark.parametrize("configured", [None, "confirmed", "pending"])
async def test_terminal_status_survives_awaiting_payment_and_policy(native_db, status, expected, configured):
    row = source(status=status, payment_method="wating", payment_status="pending")
    policies = [(status, configured)] if configured is not None else []
    facts = await loaded(native_db, [row], policies)
    assert facts[0]["status_category"] == expected
    assert facts[0]["confirmed"] is False
    assert facts[0]["profit_before_ads_sar"] is None


@pytest.mark.asyncio
async def test_custom_merchant_confirmation_policy_still_applies(native_db):
    facts = await loaded(native_db, [source(status="merchant-confirmed")], [("merchant-confirmed", "confirmed")])
    assert facts[0]["status_category"] == "confirmed"
    assert facts[0]["confirmed"] is True
    assert facts[0]["order_margin_before_shared_operating_expenses_sar"] == 41.1


@pytest.mark.asyncio
async def test_completed_status_does_not_bypass_missing_awaiting_payment_proof(native_db):
    facts = await loaded(native_db, [source(payment_method="wating", payment_status="pending")])
    assert facts[0]["status_category"] == "pending"
    assert facts[0]["confirmed"] is False
    assert facts[0]["order_margin_before_shared_operating_expenses_sar"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("category", ["cancelled", "refunded"])
async def test_custom_terminal_policy_is_not_erased_by_payment_review(native_db, category):
    facts = await loaded(native_db, [source(status="merchant-terminal", payment_method="wating", payment_status="pending")],
        [("merchant-terminal", category)])
    assert facts[0]["status_category"] == category and facts[0]["confirmed"] is False


@pytest.mark.asyncio
async def test_loaded_cohort_propagates_to_product_business_and_campaign_totals(native_db, monkeypatch):
    from mezan_mcp import ads_decision_marketing as marketing
    from mezan_mcp.ads_decision_reports import business_profitability
    import expenses_routes
    import recurring_obligations_routes

    facts = await loaded(native_db, [source(), source("review", "in_review"),
        source("cancelled", "cancelled", payment_method="wating", payment_status="pending"),
        source("refunded", "refunded", payment_method="wating", payment_status="pending")],
        [("in_review", "confirmed")])
    product = product_summary(facts, {})[0]
    assert product["confirmed_orders"] == 1
    assert product["pending_orders"] == 1 and product["cancelled_orders"] == 1
    assert product["refunded_orders"] == 1
    assert product["revenue_sar"] == 115 and product["quantity"] == 1
    assert product["order_margin_before_shared_operating_expenses_sar"] == 41.1

    async def payroll(*args):
        return {"salaries_total": 20}

    async def recurring(*args):
        return {"total": 10, "rentals_total": 10, "renewals_total": 0, "by_type": {}}

    async def spend(*args, **kwargs):
        return {"total_spend_sar": 30, "complete": True}

    monkeypatch.setattr(expenses_routes, "compute_operating_expenses_for_range", payroll)
    monkeypatch.setattr(recurring_obligations_routes, "compute_recurring_obligations_for_range", recurring)
    monkeypatch.setattr(marketing, "spend_for_period", spend)
    business = await business_profitability(DecisionDatabase(native_db, OWNER), OWNER, PERIOD, facts, SCOPES)
    assert business["confirmed_orders"] == 1
    assert business["pending_orders"] == business["cancelled_orders"] == business["refunded_orders"] == 1
    assert business["confirmed_sales_sar"] == 115
    assert business["order_margin_before_shared_operating_expenses_sar"] == 41.1
    assert business["net_profit_sar"] is None and business["contribution_before_ads_sar"] is None

    await native_db[marketing.ACCOUNTS].insert_one({"user_id": OWNER, "provider": "meta_ads",
        "external_account_id": "account", "ad_account_id": "account", "mezan_integration_account_id": "native-account",
        "connection_provenance": "api_connection", "connection_status": "connected",
        "currency": "SAR", "timezone": "Asia/Riyadh"})
    await native_db[marketing.LEDGER].insert_many([{"user_id": OWNER, "order_key": row["order_key"],
        "order_created_at": "2026-12-26T10:00:00Z", "attribution": {"quality": "confirmed", "decision_safe": True,
            "provider": "meta", "account_id": "account", "campaign_id": "campaign"}} for row in facts])
    await native_db[marketing.META_CAMPAIGNS].insert_one({"user_id": OWNER, "ad_account_id": "account",
        "campaign_id": "campaign", "date": "2026-12-26", "currency_native": "SAR", "spend_native": 30,
        "purchases": 4, "purchase_value_native": 460, "clicks": 20, "observed_at": PERIOD["now"].isoformat()})
    campaign = (await marketing.campaign_profitability(DecisionDatabase(native_db, OWNER), OWNER,
        PERIOD, facts, scopes=SCOPES))["items"][0]
    assert campaign["salla"]["confirmed_orders"] == 1
    assert campaign["salla"]["pending_orders"] == campaign["salla"]["cancelled_orders"] == campaign["salla"]["refunded_orders"] == 1
    assert campaign["salla"]["revenue_sar"] == 115
    assert campaign["order_margin_before_shared_operating_expenses_sar"] == 41.1
    assert campaign["order_margin_after_ads_before_unallocated_expenses_sar"] == 11.1
    assert campaign["profit_after_advertising_sar"] is None and not campaign["eligible_to_scale"]


@pytest.mark.parametrize("authority", ["order_snapshot", "bundle_snapshot"])
def test_product_and_bundle_cost_include_packaging_customization_and_quantity_once(authority):
    row = source()
    row["products"][0]["quantity"] = 2
    cost = actual_cost(cost_authority=authority)
    fact = order_facts(row, [cost], {}, {}, "confirmed")
    # 115 inclusive sales -15 explicit VAT -40 whole-line actual product cost
    # -12 shipping -6 net fee -.90 fee VAT -5 proved direct expense =36.10.
    assert fact["product_cost_sar"] == 40
    assert fact["profit_before_ads_sar"] == 36.1
    assert fact["order_margin_before_shared_operating_expenses_sar"] == 41.1
    line = fact["products"][0]
    assert line["supplier_cost_sar"] == 30 and line["product_resources_cost_sar"] == 7
    assert line["customization_cost_sar"] == 3 and line["packaging_cost_sar"] == 4
    assert line["product_cost_sar"] == 40 and line["profit_before_ads_sar"] == 36.1
    assert Decimal(str(line["payment_fees_sar"])) == Decimal("6.90")


@pytest.mark.parametrize("missing", ["historical_cost_verified", "mezan_cost_complete", "calculation_cost_available"])
def test_missing_product_or_bundle_proof_never_becomes_zero(missing):
    fact = order_facts(source(), [actual_cost(**{missing: False})], {}, {}, "confirmed")
    assert fact["product_cost_sar"] is None and fact["profit_before_ads_sar"] is None
    assert fact["order_margin_before_shared_operating_expenses_sar"] is None


@pytest.mark.parametrize("component", ["shipping", "payment"])
def test_missing_actual_charge_proof_keeps_profit_unknown_despite_raw_zero(component):
    row = source(actual_payment_fee=0, actual_payment_vat=0, shipping_cost=0)
    proof = qualified_costs()
    proof[component].update(complete=False, amount_sar=None, known_subtotal_sar="0.00")
    fact = order_facts(row, [actual_cost()], {}, {}, "confirmed", native_cost_evidence=proof)
    assert fact["shipping_cost_sar" if component == "shipping" else "payment_fees_sar"] is None
    assert fact["profit_before_ads_sar"] is None
    assert fact["order_margin_before_shared_operating_expenses_sar"] is None


def test_unproved_operating_expense_does_not_fill_strict_profit_or_cpa():
    row = source()
    row["profit_facts"].pop("direct_operating_expenses_complete")
    fact = order_facts(row, [actual_cost()], {}, {}, "confirmed")
    assert fact["direct_operating_expenses_sar"] is None and fact["profit_before_ads_sar"] is None
    assert fact["order_margin_before_shared_operating_expenses_sar"] == 41.1
    product = product_summary([fact], {})[0]
    assert product["break_even_cpa_sar"] is None and product["target_cpa_sar"] is None
    assert product["profit_after_ads_sar"] is None and not product["complete"]


def test_native_frozen_product_breakdown_is_not_lost_or_repriced():
    import json
    from order_cost_authority import calculate_catalog_line_cost, line_fingerprint, resolve_order_line_cost

    row = source()
    item = row["products"][0]
    item.update(order_item_id="line", quantity=2,
        options_raw=[{"option_id": "service", "value_id": "yes"}])
    calculated = calculate_catalog_line_cost(item, product={"name": "DO-NOT-EMIT-PRODUCT-NAME"},
        profile={"base_cost": 10}, product_bindings=[{"id": "binding", "resource_id": "box-resource", "quantity": 1}],
        option_bindings=[{"id": "service-binding", "option_id": "service", "value_id": "yes",
            "mode": "direct", "direct_amount": 5, "name": "DO-NOT-EMIT-SERVICE-NAME"}],
        resources={"box-resource": {"unit_cost": 2, "name": "DO-NOT-EMIT-BOX-NAME"}})
    calculated.update(cost_stage="actual", cost_authority="order_snapshot", historical_cost_verified=True)
    saved = {"quantity": 2, "product_id": "product", "line_fingerprint": line_fingerprint(item), "cost": calculated}
    frozen = resolve_order_line_cost(item, order_number=row["order_number"], catalog_cost={"line_total": 9999},
        authority={"lines": {(row["order_number"], "line"): saved}})
    fact = order_facts(row, [frozen], {}, {}, "confirmed")
    product = fact["products"][0]
    assert product["product_cost_sar"] == 34  # (10 base +2 resource +5 service) *2.
    assert product["profit_before_ads_sar"] == 42.1
    assert len(product["cost_components"]) == 3
    assert sum(Decimal(str(part["total_cost"])) for part in product["cost_components"]) == Decimal("34")
    assert sorted(part["quantity"] for part in product["cost_components"]) == [2, 2, 2]
    assert sorted(part["unit_cost"] for part in product["cost_components"]) == [2, 5, 10]
    assert product["cost_components_complete"] is True
    assert product["packaging_cost_sar"] is None  # Generic native resource names are not packaging proof.
    assert "DO-NOT-EMIT" not in json.dumps(product)


def test_actual_bundle_unit_breakdown_preserves_distinct_consumed_costs():
    import json
    from order_cost_authority import _bundle_cost

    recipe = {"leaf_id": "product-leaf", "kind": "product", "product_id": "frozen-product", "quantity": "1"}
    units = [{"unit_index": index, "state": "consumed", "bundle_leaves": [
        {**recipe, "actual_cost": amount, "consumed_quantity": "1", "state": "consumed",
            "name": "DO-NOT-EMIT-CONSUMED-NAME"}]} for index, amount in enumerate(("20.005", "30.005"))]
    frozen = _bundle_cost({"estimated_cost": "999", "leaves": [recipe]}, 2, units)
    assert frozen["cost_stage"] == "actual" and frozen["line_total"] == 50.01
    row = source()
    row["products"][0]["quantity"] = 2
    fact = order_facts(row, [frozen], {}, {}, "confirmed")
    product = fact["products"][0]
    assert product["product_cost_sar"] == 50.01
    assert product["profit_before_ads_sar"] == 26.09
    assert len(product["cost_components"]) == 2
    assert sorted(part["quantity"] for part in product["cost_components"]) == [1, 1]
    assert sorted(part["unit_cost"] for part in product["cost_components"]) == [20.005, 30.005]
    assert sum(Decimal(str(part["total_cost"])) for part in product["cost_components"]) == Decimal("50.010")
    assert product["cost_components_complete"] is True
    assert "DO-NOT-EMIT" not in json.dumps(product)


@pytest.mark.parametrize("invalid", ["mismatched_total", "nonfinite", "nested_amount", "too_many_cells"])
def test_unusable_native_breakdown_is_unknown_without_changing_authoritative_total(invalid):
    row = source()
    row["products"][0]["quantity"] = 2
    cell = {"key": "base", "kind": "product", "status": "costed", "unit_cost": 20,
        "label": "DO-NOT-EMIT-NATIVE-LABEL"}
    details = [cell]
    if invalid == "mismatched_total":
        cell["unit_cost"] = 21
    elif invalid == "nonfinite":
        cell["unit_cost"] = float("nan")
    elif invalid == "nested_amount":
        cell["unit_cost"] = {"amount": 20}
    else:
        details = [{**cell, "key": str(index), "unit_cost": .2 if index < 100 else 0} for index in range(101)]
    cost = actual_cost(cost_detail_cells=details)
    cost.pop("components_detail")
    product = order_facts(row, [cost], {}, {}, "confirmed")["products"][0]
    assert product["product_cost_sar"] == 40 and product["profit_before_ads_sar"] == 36.1
    assert product["cost_components"] == []
    assert product["cost_components_complete"] is False
    assert product["cost_components_missing_data"]
    assert product["packaging_cost_sar"] is None


def test_overflowing_optional_unit_total_does_not_break_authoritative_profit():
    cost = actual_cost(quantity=1, cost_detail_units=[{"quantity": 1, "line_total": "1E+1000000",
        "cost_detail_cells": [{"key": "base", "kind": "product", "status": "costed", "unit_cost": 40}]}])
    cost.pop("components_detail")
    product = order_facts(source(), [cost], {}, {}, "confirmed")["products"][0]
    assert product["product_cost_sar"] == 40 and product["profit_before_ads_sar"] == 36.1
    assert product["cost_components"] == [] and product["cost_components_complete"] is False
    assert product["cost_components_missing_data"]


@pytest.mark.parametrize("root_scope", [None, True])
def test_explicit_incomplete_consumed_unit_scope_cannot_be_promoted_by_parent(root_scope):
    cost = actual_cost(quantity=1, cost_detail_units=[{"quantity": 1, "line_total": 40,
        "cost_detail_scope_complete": False,
        "cost_detail_cells": [{"key": "base", "kind": "product", "status": "costed", "unit_cost": 40}]}])
    if root_scope is not None:
        cost["cost_detail_scope_complete"] = root_scope
    cost.pop("components_detail")
    product = order_facts(source(), [cost], {}, {}, "confirmed")["products"][0]
    assert product["product_cost_sar"] == 40 and product["profit_before_ads_sar"] == 36.1
    assert product["cost_components_complete"] is False
    assert product["cost_components_missing_data"]


@pytest.mark.parametrize("status", ["included_in_base", "not_required"])
def test_native_unbilled_cells_do_not_add_a_charge(status):
    cost = actual_cost(quantity=1, cost_detail_cells=[
        {"key": "base", "kind": "product", "status": "costed", "unit_cost": 40},
        {"key": "unbilled", "kind": "component", "status": status, "unit_cost": None}])
    cost.pop("components_detail")
    product = order_facts(source(), [cost], {}, {}, "confirmed")["products"][0]
    assert product["product_cost_sar"] == 40 and product["profit_before_ads_sar"] == 36.1
    assert product["cost_components_complete"] is True
    assert len(product["cost_components"]) == 1
    assert product["cost_components"][0]["total_cost"] == 40


@pytest.mark.parametrize("packaging", [-1, 41])
def test_invalid_legacy_packaging_does_not_invent_a_cost_or_change_parent(packaging):
    cost = actual_cost(components_detail=[{"kind": "packaging", "total_cost": packaging}])
    product = order_facts(source(), [cost], {}, {}, "confirmed")["products"][0]
    assert product["product_cost_sar"] == 40 and product["profit_before_ads_sar"] == 36.1
    assert product["packaging_cost_sar"] is None


@pytest.mark.parametrize("refund", [None, 10])
def test_cancellation_is_distinct_from_refund_adjustment(refund):
    row = source(status="cancelled")
    if refund is not None:
        row["actual_partial_refund_amount"] = refund
    fact = order_facts(row, [actual_cost()], {}, {}, "cancelled")
    assert fact["confirmed"] is False and fact["profit_before_ads_sar"] is None
    assert fact["refund_adjustment_present"] is (refund is not None)
    # The existing generic adjustment-review gap is retained for compatibility;
    # an explicit refund flag, rather than that gap, controls refund counts.
    assert "refund_cost_reconciliation_required" in fact["missing_data"]
    product = product_summary([fact], {})[0]
    assert product["cancelled_orders"] == 1
    assert product["refunded_orders"] == (1 if refund is not None else 0)
