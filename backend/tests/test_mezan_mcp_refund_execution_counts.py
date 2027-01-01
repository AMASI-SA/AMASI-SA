"""Pending refund holds profit; executed refund counts use distinct orders."""
from copy import deepcopy

import pytest

from mezan_mcp.ads_decision_profit import order_facts, product_summary


def order(number="synthetic-order", **changes):
    return {"user_id": "synthetic-owner", "order_number": number, "order_id": "native-" + number,
        "order_status": "completed", "currency": "SAR", "original_currency": "SAR",
        "total_amount": 115, "total_amount_sar": 115, "tax": 15, "discount": 0,
        "payment_fee_status": "actual", "actual_payment_fee": 6, "actual_payment_vat": .9,
        "profit_facts": {"known": True, "revenue_sar": 115, "net_profit_sar": 999,
            "shipping_sar": 12, "fees_sar": 6.9, "direct_operating_expenses_complete": True,
            "direct_operating_expenses_sar": 5},
        # Two purchased lines share one product identity. Refund count is per
        # order, while ordinary quantity and whole-line costs remain separate.
        "products": [{"id": "first", "product_id": "product", "sku": "SYNTHETIC-REFUND",
            "quantity": 1, "total_price": 57.5},
            {"id": "second", "product_id": "product", "sku": "SYNTHETIC-REFUND",
            "quantity": 1, "total_price": 57.5}], **changes}


def fact(number="synthetic-order", *, category="confirmed", **changes):
    cost = {"historical_cost_verified": True, "mezan_cost_complete": True,
        "calculation_cost_available": True, "cost_stage": "actual", "cost_authority": "order_snapshot",
        "line_total": 20, "base_total": 20, "product_components_total": 0, "selected_options_total": 0}
    return order_facts(order(number, **changes), [deepcopy(cost), deepcopy(cost)], {}, {}, category)


def test_pending_refund_holds_profit_without_counting_an_executed_refund():
    result = fact(pending_refund_amount=20)
    assert result["confirmed"] is False
    assert result["profit_before_ads_sar"] is None
    assert result["order_margin_before_shared_operating_expenses_sar"] is None
    assert "refund_cost_reconciliation_required" in result["missing_data"]
    assert all(line["profit_before_ads_sar"] is None for line in result["products"])
    product = product_summary([result], {})[0]
    assert product["all_orders"] == 1 and product["confirmed_orders"] == 0
    assert product["refunded_orders"] == 0
    assert product["profit_before_ads_sar"] is None
    assert result["refund_adjustment_present"] is False


@pytest.mark.parametrize("pending", [0, 20])
def test_actual_partial_refund_counts_once_with_duplicate_product_lines(pending):
    result = fact(actual_partial_refund_amount=10, pending_refund_amount=pending)
    product = product_summary([result], {})[0]
    assert len(result["products"]) == 2
    assert result["refund_adjustment_present"] is True
    assert result["confirmed"] is False and result["profit_before_ads_sar"] is None
    assert product["all_orders"] == 1 and product["refunded_orders"] == 1


def test_executed_refund_count_uses_distinct_orders_and_excludes_pending_only():
    partial = fact("partial", actual_partial_refund_amount=10, pending_refund_amount=20)
    full = fact("full", actual_refund_amount=115, pending_refund_amount=5)
    pending = fact("pending", pending_refund_amount=20)
    product = product_summary([partial, full, pending, deepcopy(partial)], {})[0]
    assert product["all_orders"] == 3
    assert product["refunded_orders"] == 2
    assert product["confirmed_orders"] == 0 and product["profit_before_ads_sar"] is None


@pytest.mark.parametrize("category,refunded", [("cancelled", 0), ("refunded", 1)])
def test_terminal_lifecycle_classification_is_preserved(category, refunded):
    result = fact(category=category, order_status=category, pending_refund_amount=20)
    assert result["status_category"] == category
    assert result["confirmed"] is False and result["profit_before_ads_sar"] is None
    product = product_summary([result], {})[0]
    assert product["cancelled_orders"] == (1 if category == "cancelled" else 0)
    assert product["refunded_orders"] == refunded


def test_zero_pending_or_actual_fields_do_not_change_confirmed_order_economics():
    result = fact(actual_refund_amount=0, actual_partial_refund_amount=0, pending_refund_amount=0)
    assert result["confirmed"] is True and result["refund_adjustment_present"] is False
    # 115 sales -15 VAT -40 goods -12 shipping -6.90 fees -5 direct expense.
    assert result["profit_before_ads_sar"] == 36.1
    product = product_summary([result], {})[0]
    assert product["quantity"] == 2
    assert product["confirmed_orders"] == 1 and product["refunded_orders"] == 0
