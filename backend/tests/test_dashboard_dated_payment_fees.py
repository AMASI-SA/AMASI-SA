"""Dashboard estimates use the saved historical fee authority, never today's alias badge."""
from copy import deepcopy
from datetime import date
from pathlib import Path
import ast

import pytest

from dashboard_ads_costs import DashboardAdsCostCollector
from dashboard_payment_fees import (
    dashboard_fee_breakdown, enforce_dashboard_fee_completeness, attach_fee_source_evidence,
)
from dashboard_v2_ad_costs import merge_ad_bank_fees_into_dashboard
from excel_parser import match_settings
from orders_db import orders_to_parsed


def policy(**changes):
    return {"id": "emkan-terms", "provider": "emkan", "currency": "SAR", "status": "active",
            "effective_from": "2026-11-01", "fee_model_version": 2,
            "confirmed_by": "owner", "confirmed_at": "2026-11-01T00:00:00Z", "evidence": "approved terms",
            "components": [{"id": "fee", "percentage": "6.99", "fixed_amount": "1.50",
                            "vat_treatment": "exclusive", "vat_rate": "15", "vat_basis": "unrounded_fee",
                            "refund_fee_treatment": "retain"}], **changes}


def context(**changes):
    return {"policies": [policy()], "source_mode": "mz2_policies", "complete": True,
            "statement_plans": {}, "as_of": "2026-11-21", **changes}


def order(**changes):
    return {"order_number": "order-a", "payment_method": "EmkanInstallment", "total_amount": 100,
            "currency": "SAR", "order_date": "2026-11-15", "order_status": "completed",
            "shipping_company": "carrier", "products": [{"quantity": 1}], **changes}


def legacy(rate=50):
    return [{"name": "إمكان", "commission_percent": rate, "fixed_fee": 8, "vat_percent": 15}]


def edited_salla_order():
    """Synthetic native shape: original tender, reduced total and refund summary."""
    raw = {
        "id": "native-edited-order", "reference_id": "edited-order", "currency": "SAR",
        "created_at": "2026-11-15T06:19:29Z", "updated_at": "2026-11-15T17:26:44Z",
        "status": {"slug": "in_progress"}, "payment_method": "mada",
        "amounts": {"total": {"amount": 306.74, "currency": "SAR"}},
        "payment_methods": [{"payment_method": "mada", "provider": "apple_pay",
                             "amount": "409.34", "transaction_reference": "capture-edited"}],
        "payment_actions": {
            "refund_action": {"paid_amount": {"amount": 306.74, "currency": "SAR"},
                "refunded_transactions": [{"payment_method": "mada",
                    "amount": {"amount": 102.60, "currency": "SAR"}}],
                "pending_refund_amount": None, "refund_amount": {"amount": 0, "currency": "SAR"}},
            "remaining_action": {"paid_amount": {"amount": 306.74, "currency": "SAR"},
                "has_remaining_amount": False, "remaining_amount": None},
        },
    }
    return order(user_id="owner", order_number="edited-order", payment_method="mada",
                 total_amount=306.74, _dashboard_fee_source=raw)


def edited_salla_context():
    terms = policy(id="salla-mada", provider="salla", payment_method="mada")
    terms["components"][0]["percentage"] = "1"
    terms["components"][0]["fixed_amount"] = "1"
    # The existing tariff may omit return-credit terms. The requested Salla
    # behavior retains the original capture commission after an item deletion.
    terms["components"][0].pop("refund_fee_treatment")
    return context(owner_id="owner", policies=[terms])


@pytest.mark.asyncio
@pytest.mark.parametrize("paid,has_remaining,expected_complete", [
    ("132.70", False, True), ("132.71", False, False),
    ("132.66", False, False), ("132.70", True, False),
])
async def test_salla_small_paid_excess_uses_official_order_total(paid, has_remaining, expected_complete):
    source, ctx = edited_salla_order(), edited_salla_context()
    source.update(total_amount=132.68, payment_method="credit_card")
    ctx["policies"][0]["payment_method"] = "credit_card"
    ctx["policies"][0]["components"][0].update(percentage="50", fixed_amount="0", vat_rate="0")
    raw = source["_dashboard_fee_source"]
    raw.update(payment_method="credit_card", amounts={"total": {"amount": 132.68, "currency": "SAR"}},
               payment_methods=[{"payment_method": "credit_card", "amount": paid}])
    raw["payment_actions"] = {
        "refund_action": {"paid_amount": {"amount": paid, "currency": "SAR"}, "refunded_transactions": []},
        "remaining_action": {"paid_amount": {"amount": paid, "currency": "SAR"},
                             "has_remaining_amount": has_remaining, "remaining_amount": None},
    }
    before = deepcopy(source)
    result = await dashboard_fee_breakdown([source], [], ctx)
    assert result["payment_fees_complete"] is expected_complete
    assert source == before
    if expected_complete:
        assert result["total_payment_fees"] == 66.34
        assert result["payment_breakdown"][0]["total_sales"] == 132.68
        assert result["payment_fee_estimate_sources"][0]["paid_excess_amount"] == "0.02"
        assert result["fee_review_orders"] == []
    else:
        assert result["fee_review_reasons"] == ["provider_payment_amount_conflict"]


@pytest.mark.asyncio
@pytest.mark.parametrize("edited,expected", [(False, 3.68), (True, 5.85)])
async def test_salla_native_order_day_survives_a_later_resource_creation_clock(edited, expected):
    source, ctx = edited_salla_order(), edited_salla_context()
    raw = source["_dashboard_fee_source"]
    raw["date"] = {"date": "2026-11-15 23:23:29.000000", "timezone": "Asia/Riyadh"}
    raw["created_at"] = "2026-11-15T20:23:29Z"
    raw["updated_at"] = "2026-11-15T20:26:44Z"
    ctx.update(as_of="2026-11-15", evidence_as_of="2026-11-16T00:30:00+03:00")
    if not edited:
        source.update(order_number="ordinary-clock", payment_method="credit_card", total_amount=100)
        raw.update(id="native-ordinary-clock", reference_id="ordinary-clock", payment_method="credit_card")
        raw["amounts"]["total"]["amount"] = 100
        raw["payment_methods"] = [{"payment_method": "credit_card", "amount": "100",
                                   "transaction_reference": "ordinary-clock-capture"}]
        for action in raw["payment_actions"].values():
            action["paid_amount"]["amount"] = 100
        raw["payment_actions"]["refund_action"]["refunded_transactions"] = []
        terms = ctx["policies"][0]
        terms["payment_method"] = "credit_card"
        terms["components"][0]["percentage"] = "2.2"
    first = await dashboard_fee_breakdown([source], [], ctx)
    assert first["payment_fees_complete"] is True
    assert first["total_payment_fees"] == expected
    # Salla's canonical `date` still proves the original order day. A later
    # resource/snapshot `created_at` must not make a previously numeric fee
    # disappear from that cohort. This does not invent a payment event date.
    raw["created_at"] = "2026-11-16T00:19:23+03:00"
    raw["updated_at"] = "2026-11-16T00:21:40+03:00"
    before = deepcopy((source, ctx))
    refreshed = await dashboard_fee_breakdown([source], [], ctx)
    assert refreshed["payment_fees_complete"] is True
    assert refreshed["total_payment_fees"] == expected
    assert refreshed["payment_breakdown"][0]["total_sales"] == source["total_amount"]
    assert (source, ctx) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("proof", ["capture", "paid_at"])
async def test_native_order_day_never_moves_an_explicit_future_capture_into_the_report(proof):
    source, ctx = edited_salla_order(), edited_salla_context()
    source["total_amount"] = 100
    raw = source["_dashboard_fee_source"]
    raw["amounts"]["total"]["amount"] = 100
    raw["payment_methods"][0]["amount"] = "100"
    for action in raw["payment_actions"].values():
        action["paid_amount"]["amount"] = 100
    raw["payment_actions"]["refund_action"]["refunded_transactions"] = []
    raw["date"] = {"date": "2026-11-15 23:23:29.000000", "timezone": "Asia/Riyadh"}
    future = "2026-11-16T00:02:00+03:00"
    raw["payment"] = ({"captures": [{"id": "future-capture", "amount": "100", "currency": "SAR",
                                     "captured_at": future}]} if proof == "capture"
                      else {"status": "paid", "paid_amount": "100", "currency": "SAR", "paid_at": future})
    ctx.update(as_of="2026-11-15", evidence_as_of="2026-11-16T00:30:00+03:00")
    result = await dashboard_fee_breakdown([source], [], ctx)
    assert result["payment_fees_complete"] is False
    assert result["total_payment_fees"] == 0
    assert result["fee_review_reasons"]
    if proof == "capture":
        assert "provider_fee_transaction_date_invalid" in result["fee_review_reasons"]


@pytest.mark.asyncio
@pytest.mark.parametrize("native_day", ["not-a-date", {}, 0,
    {"date": "2026-11-16 00:01:00.000000", "timezone": "Asia/Riyadh"}])
async def test_invalid_or_future_native_order_day_never_borrows_a_usable_resource_clock(native_day):
    source, ctx = edited_salla_order(), edited_salla_context()
    source["total_amount"] = 100
    raw = source["_dashboard_fee_source"]
    raw["amounts"]["total"]["amount"] = 100
    raw["payment_methods"][0]["amount"] = "100"
    for action in raw["payment_actions"].values():
        action["paid_amount"]["amount"] = 100
    raw["payment_actions"]["refund_action"]["refunded_transactions"] = []
    raw["date"] = native_day
    ctx.update(as_of="2026-11-15", evidence_as_of="2026-11-16T00:30:00+03:00")
    result = await dashboard_fee_breakdown([source], [], ctx)
    assert result["payment_fees_complete"] is False
    assert result["total_payment_fees"] == 0
    assert result["fee_review_reasons"]


@pytest.mark.asyncio
async def test_salla_item_deletion_retains_original_commission_and_current_sales():
    source, ctx = edited_salla_order(), edited_salla_context()
    before = deepcopy((source, ctx))
    result = await dashboard_fee_breakdown([source], [], ctx)
    assert result["payment_fees_complete"] is True
    # Original principal 409.34: percentage 4.09 + fixed 1.00 + VAT .76.
    # The reduced 306.74 order would incorrectly charge just 4.68.
    assert result["total_payment_fees"] == 5.85
    row, = result["payment_breakdown"]
    assert row["total_sales"] == 306.74 and row["net_amount"] == 300.89
    assert row["fee_sources"] == ["retained_original_payment_after_edit"]
    assert row["fees_estimated"] is True and row["estimated_orders_count"] == 1
    estimate, = row["fee_estimate_sources"]
    assert estimate["original_payment_amount"] == "409.34"
    assert estimate["observed_refund_amount"] == "102.60"
    assert estimate["current_order_amount"] == "306.74"
    assert "capture-edited" not in str(estimate)
    assert (source, ctx) == before
    assert await dashboard_fee_breakdown([source], [], ctx) == result


@pytest.mark.asyncio
async def test_edited_salla_order_does_not_hide_or_double_other_commissions():
    source, ctx = edited_salla_order(), edited_salla_context()
    ordinary = order(user_id="owner", order_number="ordinary", payment_method="mada")
    result = await dashboard_fee_breakdown([source, ordinary], [], ctx)
    assert result["payment_fees_complete"] is True
    assert result["total_payment_fees"] == 8.15  # 5.85 + ordinary 100 SAR fee 2.30.
    assert result["payment_breakdown"][0]["total_sales"] == 406.74
    assert result["estimated_orders_count"] == 1


@pytest.mark.asyncio
async def test_edited_salla_native_zoned_dates_and_multiple_item_refunds_charge_once():
    source, ctx = edited_salla_order(), edited_salla_context()
    raw = source["_dashboard_fee_source"]
    raw["date"] = {"date": "2026-11-15 09:19:29.000000", "timezone": "Asia/Riyadh"}
    raw.pop("created_at")
    raw["updated_at"] = {"date": "2026-11-15 20:26:44.000000", "timezone": "Asia/Riyadh"}
    raw["payment_actions"]["refund_action"]["refunded_transactions"] = [
        {"payment_method": "mada", "amount": {"amount": value, "currency": "SAR"}}
        for value in (60, 42.60)]
    result = await dashboard_fee_breakdown([source], [], ctx)
    assert result["payment_fees_complete"] is True
    assert result["total_payment_fees"] == 5.85
    assert result["estimated_orders_count"] == 1
    assert result["payment_breakdown"][0]["total_sales"] == 306.74


@pytest.mark.asyncio
@pytest.mark.parametrize("path,value", [
    ("payment_methods.0.amount", "409.35"),
    ("payment_methods.0.amount", "409.341"),
    ("payment_methods.0.transaction_reference", ""),
    ("payment_methods.0.transaction_reference", True),
    ("payment_methods.0.currency", "USD"),
    ("payment_actions.refund_action.refunded_transactions.0.amount.amount", 102.61),
    ("payment_actions.refund_action.refunded_transactions.0.amount.amount", -102.6),
    ("payment_actions.refund_action.refunded_transactions.0.amount.currency", "USD"),
    ("payment_actions.refund_action.refunded_transactions.0.payment_method", "credit_card"),
    ("payment_actions.refund_action.refunded_transactions.0.status", "pending"),
    ("payment_actions.refund_action.paid_amount.amount", 305.74),
    ("payment_actions.refund_action.pending_refund_amount", 1),
    ("payment_actions.remaining_action.paid_amount.amount", 305.74),
    ("payment_actions.remaining_action.has_remaining_amount", True),
    ("payment_actions.remaining_action.remaining_amount", 1),
    ("amounts.total.amount", 305.74),
    ("reference_id", "another-order"),
    ("id", None),
    ("id", True),
    ("updated_at", "2026-11-22T12:00:00Z"),
    ("updated_at", "2026-11-14T12:00:00Z"),
    ("updated_at", "2026-11-15T12:00:00"),
    ("created_at", None),
    ("is_pending_payment", True),
    ("payment_status", "authorized"),
    ("status.slug", "cancelled"),
])
async def test_edited_salla_estimate_never_hides_conflicting_or_missing_proof(path, value):
    source, ctx = edited_salla_order(), edited_salla_context()
    target = source["_dashboard_fee_source"]
    parts = path.split(".")
    for part in parts[:-1]:
        target = target[int(part)] if isinstance(target, list) else target[part]
    target[int(parts[-1]) if isinstance(target, list) else parts[-1]] = value
    before = deepcopy((source, ctx))
    result = await dashboard_fee_breakdown([source], [], ctx)
    assert result["payment_fees_complete"] is False
    assert result["total_payment_fees"] == 0
    assert result["fee_review_reasons"]
    assert (source, ctx) == before


@pytest.mark.asyncio
async def test_edited_salla_does_not_override_explicit_return_credit_or_processing_policy():
    source, ctx = edited_salla_order(), edited_salla_context()
    ctx["policies"][0]["components"][0]["refund_fee_treatment"] = "recalculate"
    result = await dashboard_fee_breakdown([source], [], ctx)
    assert not result["payment_fees_complete"]
    assert result["fee_review_reasons"] == ["provider_refund_fee_policy_conflict"]
    ctx = edited_salla_context()
    ctx["policies"].append(policy(id="refund-processing", provider="salla", payment_method="mada", event_type="refund"))
    assert not (await dashboard_fee_breakdown([source], [], ctx))["payment_fees_complete"]


@pytest.mark.asyncio
async def test_edited_salla_requires_owner_and_one_unchanged_historical_tariff():
    source, ctx = edited_salla_order(), edited_salla_context()
    source["user_id"] = "other-owner"
    assert not (await dashboard_fee_breakdown([source], [], ctx))["payment_fees_complete"]
    source["user_id"] = "owner"
    previous = deepcopy(ctx["policies"][0]); previous.update(id="previous", effective_to="2026-11-15")
    current = deepcopy(ctx["policies"][0]); current.update(id="current", effective_from="2026-11-16")
    current["components"][0]["percentage"] = "2"
    ctx["policies"] = [previous, current]
    source["_dashboard_fee_source"]["updated_at"] = "2026-11-17T12:00:00Z"
    assert not (await dashboard_fee_breakdown([source], [], ctx))["payment_fees_complete"]


@pytest.mark.asyncio
async def test_edited_salla_tender_reference_cannot_charge_two_different_orders():
    first, ctx = edited_salla_order(), edited_salla_context()
    second = deepcopy(first)
    second["order_number"] = second["_dashboard_fee_source"]["reference_id"] = "second-order"
    second["_dashboard_fee_source"]["id"] = "second-native-order"
    result = await dashboard_fee_breakdown([first, second], [], ctx)
    assert result["payment_fees_complete"] is False
    assert result["fee_review_reasons"] == ["provider_payment_reference_conflict"]
    assert result["total_payment_fees"] == 0


@pytest.mark.asyncio
async def test_edited_salla_actual_statement_replaces_estimate_and_collector_agrees():
    source, ctx = edited_salla_order(), edited_salla_context()
    collector = DashboardAdsCostCollector()
    collector.capture_settings({"payment_methods": [], "shipping_companies": [{"name": "carrier", "cost_per_order": 0}]})
    collector.capture_fee_context(ctx)
    collector.begin_order(source)
    collector.observe_line(source, source["products"][0], {"base_complete": True, "quantity": 1})
    collector.finish_order(source, 10)
    summary = await collector.summary([source], scope_complete=True)
    assert summary["payment_fees_sar"] == 5.85 and summary["payment_fees_complete"]
    assert summary["payment_fees_estimated"] is True
    assert summary["total_cost_sar"] == 15.85
    source.update(payment_fee_status="actual", actual_payment_fee=5.08, actual_payment_vat=.76)
    result = await dashboard_fee_breakdown([source], [], ctx)
    assert result["total_payment_fees"] == 5.84
    assert result["payment_breakdown"][0]["fee_sources"] == ["actual_statement"]
    assert not result.get("payment_fees_estimated")


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["إمكان", "امكان", "Emkan", "EmkanInstallment", "emkan_installment", "imkan"])
async def test_emkan_alias_uses_dated_fee_even_without_legacy_row(name):
    source = order(payment_method=name)
    before = deepcopy(source)
    result = await dashboard_fee_breakdown([source], [], context())
    assert result["payment_fees_complete"] is True
    assert result["total_payment_fees"] == 9.76
    assert result["payment_breakdown"][0]["fee_sources"] == ["dated_provider_policy"]
    assert source == before


@pytest.mark.asyncio
async def test_dated_policy_wins_conflicting_legacy_and_collector_matches_executive_adapter():
    orders = [order(), order(order_number="order-b", total_amount=200)]
    expected = await dashboard_fee_breakdown(orders, legacy(), context())
    collector = DashboardAdsCostCollector()
    collector.capture_settings({"payment_methods": legacy(), "shipping_companies": [{"name": "carrier", "cost_per_order": 0}]})
    collector.capture_fee_context(context())
    for source in orders:
        collector.begin_order(source)
        collector.observe_line(source, source["products"][0], {"base_complete": True, "quantity": 1})
        collector.finish_order(source, 10)
    actual = await collector.summary(orders, scope_complete=True)
    assert actual["payment_fees_sar"] == expected["total_payment_fees"] == 27.56
    assert actual["payment_fees_complete"] is True
    assert actual["total_cost_sar"] == 47.56


@pytest.mark.asyncio
@pytest.mark.parametrize("terms,source,reason", [
    (policy(effective_from="2026-11-16"), order(), "provider_fee_policy_incomplete_or_ambiguous"),
    (policy(effective_to="2026-11-14"), order(), "provider_fee_policy_incomplete_or_ambiguous"),
    (policy(plan_id="six-month"), order(), "provider_payment_plan_required"),
    (policy(), order(order_date=None), "provider_fee_transaction_date_required"),
    (policy(), order(order_date_inferred=True), "provider_fee_transaction_date_required"),
    (policy(), order(order_date="2026-11-22"), "provider_fee_transaction_date_invalid"),
])
async def test_uncovered_expired_plan_or_date_never_borrows_legacy(terms, source, reason):
    result = await dashboard_fee_breakdown([source], legacy(), context(policies=[terms]))
    assert result["payment_fees_complete"] is False
    assert result["total_payment_fees"] == 0  # Known subset only, not a proved free fee.
    assert reason in result["fee_review_reasons"]
    collector = DashboardAdsCostCollector()
    collector.capture_settings({"payment_methods": legacy()})
    collector.capture_fee_context(context(policies=[terms]))
    summary = await collector.summary([source], scope_complete=True)
    assert summary["payment_fees_sar"] is None


@pytest.mark.asyncio
async def test_actual_statement_fee_and_rebate_supersede_policy_once():
    sources = [order(payment_fee_status="actual", actual_payment_fee=1, actual_payment_vat=.15),
               order(order_number="refund", payment_fee_status="actual", actual_payment_fee=-.5, actual_payment_vat=-.08)]
    result = await dashboard_fee_breakdown(sources, legacy(), context(complete=False))
    assert result["payment_fees_complete"] is True
    assert result["total_payment_fees"] == .57
    assert result["payment_breakdown"][0]["fee_sources"] == ["actual_statement"]
    unknown = await dashboard_fee_breakdown([order(payment_fee_status="actual", actual_payment_fee=0)], legacy(), context())
    assert unknown["payment_fees_complete"] is False


@pytest.mark.asyncio
async def test_raw_statement_plan_is_bound_and_conflict_remains_unknown():
    ctx = context(policies=[policy(plan_id="six-month")], statement_plans={
        ("emkan", "order-a"): {"plan_id": "six-month", "plan_evidence": {"source": "settlement_entries"}}})
    assert (await dashboard_fee_breakdown([order()], [], ctx))["total_payment_fees"] == 9.76
    conflict = order(_dashboard_fee_source={"payment": {"plan_id": "another-product"}})
    result = await dashboard_fee_breakdown([conflict], legacy(), ctx)
    assert result["payment_fees_complete"] is False
    assert "provider_payment_plan_conflict" in result["fee_review_reasons"]


@pytest.mark.asyncio
async def test_executed_refund_uses_existing_terms_but_missing_or_foreign_refund_proof_is_unknown():
    refund = {"id": "refund-a", "amount": "50", "status": "executed", "refunded_at": "2026-11-16T12:00:00Z"}
    source = order(actual_refund_amount=50, _dashboard_fee_source={"currency": "SAR", "payment": {"refunds": [refund]}})
    result = await dashboard_fee_breakdown([source], [], context())
    assert result["payment_fees_complete"] is True
    assert result["total_payment_fees"] == 9.76  # Retained fee is not charged again.
    source["_dashboard_fee_source"]["payment"]["refunds"] = []
    assert (await dashboard_fee_breakdown([source], legacy(), context()))["payment_fees_complete"] is False
    source["_dashboard_fee_source"] = {"currency": "QAR", "payment": {"refunds": [refund]}}
    assert (await dashboard_fee_breakdown([source], legacy(), context()))["payment_fees_complete"] is False


@pytest.mark.asyncio
async def test_currency_and_split_proof_do_not_become_sar_or_single_provider():
    unknown = await dashboard_fee_breakdown([order(currency="QAR")], legacy(), context())
    assert not unknown["payment_fees_complete"]
    split = order(_dashboard_fee_source={"payment_methods": [{"payment_method": "emkan"}, {"payment_method": "cod"}]})
    assert not (await dashboard_fee_breakdown([split], legacy(), context()))["payment_fees_complete"]


@pytest.mark.asyncio
async def test_capture_proof_prevents_pricing_changed_gross_and_can_supply_missing_order_date():
    capture = {"id": "capture-a", "amount": "100", "currency": "SAR", "captured_at": "2026-11-15T12:00:00Z"}
    source = order(order_date=None, order_date_inferred=True,
                   _dashboard_fee_source={"payment": {"method": "emkan", "captures": [capture]}})
    result = await dashboard_fee_breakdown([source], [], context())
    assert result["payment_fees_complete"] is True and result["total_payment_fees"] == 9.76
    source["total_amount"] = 50
    result = await dashboard_fee_breakdown([source], legacy(), context())
    assert result["fee_review_reasons"] == ["provider_capture_original_basis_required"]
    conflict = order(_dashboard_fee_source={"payment": {"method": "paypal"}})
    assert (await dashboard_fee_breakdown([conflict], [], context()))["fee_review_reasons"] == ["provider_payment_method_conflict"]


@pytest.mark.asyncio
@pytest.mark.parametrize("raw,extra,reason", [
    ({"payment_methods": [None]}, {}, "provider_payment_shape_invalid"),
    ({"payment_methods": [{"payment_method": "emkan", "amount": 50, "transaction_reference": "a"},
                          {"payment_method": "emkan", "amount": 50, "transaction_reference": "b"}]},
     {}, "provider_split_payment_review_required"),
    ({"payment_methods": [{"payment_method": "emkan", "amount": 40, "transaction_reference": "a"}]},
     {}, "provider_payment_amount_conflict"),
    ({"payment_methods": [{"payment_method": "emkan", "amount": 100, "transaction_reference": "a", "currency": "QAR"}]},
     {}, "provider_payment_currency_conflict"),
    ({"payment": {"plan_id": "six"}, "payment_methods": [
        {"payment_method": "emkan", "amount": 100, "transaction_reference": "a", "plan_id": "four"}]},
     {}, "provider_payment_plan_conflict"),
    ({"payment": {"cancelled": "100", "cancellations": [{"id": "c1", "amount": "100",
        "status": "executed", "stage": "before_capture", "currency": "SAR"}]}},
     {"actual_canceled_amount": 100}, "provider_cancellation_execution_evidence_required"),
    ({}, {"actual_canceled_amount": 100}, "provider_cancellation_execution_evidence_required"),
    ({"created_at": "2026-11-15T12:00:00Z", "payment": {"captures": [{"id": "c1", "amount": 100,
        "currency": "SAR", "captured_at": "2026-11-01T12:00:00Z"}]}}, {}, "provider_capture_timestamp_conflict"),
    ({"created_at": "2026-11-15T12:00:00Z", "payment": {"captures": [{"id": "c1", "amount": 100,
        "currency": "SAR", "captured_at": "2026-11-15T11:00:00Z"}]}}, {}, "provider_capture_timestamp_conflict"),
])
async def test_conflicting_native_tenders_cancellations_and_capture_dates_remain_incomplete(raw, extra, reason):
    result = await dashboard_fee_breakdown([order(_dashboard_fee_source=raw, **extra)], legacy(), context())
    assert result["payment_fees_complete"] is False
    assert result["total_payment_fees"] == 0
    assert result["fee_review_reasons"] == [reason]


@pytest.mark.asyncio
@pytest.mark.parametrize("version", [1, 2])
async def test_individual_refund_currency_never_assumes_order_currency(version):
    source = order(actual_refund_amount=50, _dashboard_fee_source={"currency": "SAR", "payment": {"refunds": [
        {"id": "r1", "amount": 50, "currency": "QAR", "status": "executed", "refunded_at": "2026-11-16T12:00:00Z"}]}})
    result = await dashboard_fee_breakdown([source], legacy(), context(policies=[policy(fee_model_version=version)]))
    assert result["payment_fees_complete"] is False
    assert result["fee_review_reasons"] == ["provider_refund_currency_conversion_required"]


@pytest.mark.asyncio
async def test_native_card_rail_ambiguity_is_not_resolved_by_normalized_method():
    terms = [policy(id=rail, provider="salla", payment_method=rail) for rail in ("mada", "visa")]
    source = order(payment_method="mada", _dashboard_fee_source={"payment_methods": [
        {"payment_method": "mada", "amount": 40, "transaction_reference": "a"},
        {"payment_method": "visa", "amount": 60, "transaction_reference": "b"}]})
    result = await dashboard_fee_breakdown([source], [], context(policies=terms))
    assert result["payment_fees_complete"] is False
    assert result["fee_review_reasons"] == ["provider_payment_method_required_for_fee"]
    # A wallet wrapper and its card network for the same payment remain one fee.
    source["_dashboard_fee_source"]["payment_methods"] = [
        {"payment_method": method, "amount": 100, "transaction_reference": "one"} for method in ("apple_pay", "mada")]
    result = await dashboard_fee_breakdown([source], [], context(policies=terms))
    assert result["payment_fees_complete"] is True
    assert result["total_payment_fees"] == 9.76


@pytest.mark.asyncio
async def test_actual_statement_fee_still_wins_cancelled_or_ambiguous_native_evidence():
    source = order(payment_fee_status="actual", actual_payment_fee=-1, actual_payment_vat=-.15,
        actual_canceled_amount=100, _dashboard_fee_source={"payment_methods": [None], "payment": {"cancelled": 100}})
    result = await dashboard_fee_breakdown([source], legacy(), context())
    assert result["payment_fees_complete"] is True
    assert result["total_payment_fees"] == -1.15


@pytest.mark.asyncio
async def test_native_capture_uses_existing_normalizer_and_capture_day_tariff():
    old, new = policy(id="old", effective_to="2026-11-14"), policy(id="new", effective_from="2026-11-15")
    old["components"][0]["percentage"] = "1"
    new["components"][0]["percentage"] = "10"
    source = order(order_date="2026-11-10", _dashboard_fee_source={"created_at": "2026-11-10T12:00:00Z", "payment": {
        "method": "emkan", "status": "paid", "paid_amount": 100, "paid_at": "2026-11-16T12:00:00Z", "reference": "capture1"}})
    result = await dashboard_fee_breakdown([source], legacy(), context(policies=[old, new]))
    assert result["payment_fees_complete"] is True
    assert result["total_payment_fees"] == 13.23  # Creation-day terms would incorrectly charge 2.88.
    source["_dashboard_fee_source"]["payment"]["paid_amount"] = 40
    result = await dashboard_fee_breakdown([source], legacy(), context(policies=[old, new]))
    assert result["payment_fees_complete"] is False
    assert result["fee_review_reasons"] == ["provider_capture_original_basis_required"]
    source["_dashboard_fee_source"]["payment"].pop("reference")
    assert not (await dashboard_fee_breakdown([source], legacy(), context()))["payment_fees_complete"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stamp", [None, "2026-11-25T12:00:00Z", "2026-11-01T12:00:00Z"])
async def test_executed_refund_without_valid_period_evidence_does_not_reduce_fee(stamp):
    source = order(actual_refund_amount=100, _dashboard_fee_source={"currency": "SAR", "payment": {"refunds": [
        {"id": "r1", "amount": 100, "currency": "SAR", "status": "executed", "refunded_at": stamp}]}})
    result = await dashboard_fee_breakdown([source], legacy(), context())
    assert result["payment_fees_complete"] is False
    assert result["fee_review_reasons"] == ["provider_refund_timestamp_required" if stamp is None else "provider_refund_timestamp_conflict"]


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [
    {"payment": {"refunded_amount": 50}}, {"refunded_amount": 50},
    {"payment_actions": {"refund_action": {"refund_amount": 50}}},
    {"payment_actions": {"refund_action": {"refunded_transactions": [{"id": "native-r1", "amount": 50}]}}},
])
async def test_native_refund_observation_is_projected_and_requires_execution_evidence(raw):
    source = order()
    attach_fee_source_evidence([source], [{"order_number": "order-a", "raw_by_source": {"salla_direct": raw}}])
    result = await dashboard_fee_breakdown([source], legacy(), context())
    assert result["payment_fees_complete"] is False
    assert result["fee_review_reasons"] == ["provider_refund_execution_evidence_required"]


@pytest.mark.asyncio
async def test_no_policy_retains_aggregate_rounding_and_cod_or_bank_settings():
    sources = [order(payment_method="tamara", total_amount=1), order(payment_method="tamara", total_amount=1)]
    terms = [{"name": "tamara", "commission_percent": .5, "fixed_fee": 0, "vat_percent": 0}]
    result = await dashboard_fee_breakdown(sources, terms, context(policies=[], source_mode="legacy_settings"))
    assert result["total_payment_fees"] == match_settings(orders_to_parsed(sources), terms, [])["total_payment_fees"] == .01
    for name in ("cod", "bank_transfer"):
        terms = [{"name": name, "commission_percent": 0, "fixed_fee": 0, "vat_percent": 0}]
        result = await dashboard_fee_breakdown([order(payment_method=name)], terms, context())
        assert result["payment_fees_complete"] is True and result["total_payment_fees"] == 0


@pytest.mark.asyncio
async def test_similar_substrings_and_waiting_never_acquire_emkan_tariff():
    for name in ("not_emkan_test", "waiting", "wating"):
        result = await dashboard_fee_breakdown([order(payment_method=name)], [], context())
        assert not result["payment_fees_complete"]
        assert result["total_payment_fees"] == 0
        if name in {"waiting", "wating"}:
            assert result["fee_review_reasons"] == ["payment_awaiting_collection"]
            assert result["payment_breakdown"][0]["fee_sources"] == []
        else:
            assert result["payment_breakdown"][0]["fee_sources"] == []


def test_partial_fee_masks_dependent_totals_again_after_ad_bank_fee_merge():
    response = {"totals": {key: 123 for key in ("total_payment_fees", "net_profit", "net_sales", "expected_salla_transfer",
        "total_vat", "emkan_fees", "bnpl_fees", "bnpl_net", "bank_net", "electronic_net", "other_payment_fees")},
        "net_sales_config": {}, "payment_breakdown": [{"key": "emkan", "fee_amount": 2, "vat_amount": .3}],
        "payment_fee_authority": {"complete": False, "reason_codes": ["provider_payment_plan_required"],
            "incomplete_buckets": ["emkan"], "electronic_complete": True}}
    enforce_dashboard_fee_completeness(response)
    merge_ad_bank_fees_into_dashboard(response, {"bank_commissions": {"total_fee_sar": 2}})
    enforce_dashboard_fee_completeness(response)
    assert all(response["totals"][key] is None for key in ("total_payment_fees", "net_profit", "net_sales", "emkan_fees", "bnpl_net"))
    assert response["totals"]["bank_net"] == response["totals"]["electronic_net"] == 123
    assert response["payment_breakdown"][0]["known_fee_amount_sar"] == 2
    assert response["totals"]["ad_bank_commission_fees"] == 2


def test_raw_projection_does_not_attach_unrequested_customer_fields():
    sources = [order()]
    raw = {"created_at": "2026-11-15T12:00:00Z", "payment": {"method": "emkan"}, "customer": {"name": "private"}}
    attach_fee_source_evidence(sources, [{"order_number": "order-a", "raw_by_source": {"salla_direct": raw}}])
    assert sources[0]["_dashboard_fee_source"] == {key: raw[key] for key in ("created_at", "payment")}


def test_server_uses_shared_adapter_for_whole_and_electronic_cohorts_and_masks_final_response():
    tree = ast.parse((Path(__file__).parents[1] / "legacy_dashboard_reader.py").read_text())
    fn = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "dashboard")
    calls = [node for node in ast.walk(fn) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)]
    fee_calls = [node for node in calls if node.func.id == "dashboard_fee_breakdown"]
    assert [ast.unparse(node.args[0]) for node in fee_calls] == ["all_orders", "electronic_orders_included"]
    assert ast.unparse(fn.body[-1]) == "return enforce_dashboard_fee_completeness(response)"


def real_server_dashboard_without_bootstrap():
    """Execute the actual dashboard function without importing server/env/jobs."""
    from datetime import datetime, timezone
    from auth import DEFAULT_PAYMENT_METHODS
    from balances import compute_balances
    from dashboard_cpu_budget import CPUWorkBudget, PARSER_BUDGET_MS
    from order_currency import SALLA_RAW_CURRENCY_PROJECTION, hydrate_order_currency_fields_cooperative, summarize_orders_sar, order_total_sar
    from orders_db import orders_to_parsed_cooperative
    from salla_marketing_attribution import SALLA_RAW_ATTRIBUTION_PROJECTION, attach_projected_salla_attribution
    from settlements_routes import aggregate_settlements_by_provider, classify_14d_window

    async def ensure_user_settings(db, owner, **kwargs):
        return await db.settings.find_one({"user_id": owner})

    async def no_ads(*args):
        return {}

    async def no_operating(*args):
        return {}

    namespace = dict(locals())
    namespace.update(match_settings=match_settings, _dashboard_deepcopy=deepcopy,
        DEFAULT_SHIPPING_COMPANIES=[], DEFAULT_SHIPPING_APPROVED=["completed"], DEFAULT_COD_APPROVED=["completed"],
        DEFAULT_ELECTRONIC_NET_EXCLUDED_STATUSES=["cancelled", "بانتظار الدفع"], DEFAULT_NET_SALES_CONFIG={},
        _spend_by_date_from_ledger=no_ads, compute_operating_expenses_for_range=no_operating,
        _parse_date_or=lambda text, fallback: date.fromisoformat(text) if text else fallback)
    tree = ast.parse((Path(__file__).parents[1] / "legacy_dashboard_reader.py").read_text())
    functions = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and node.name in {"dashboard", "_is_excluded_for_electronic_net"}]
    exec(compile(ast.Module(body=functions, type_ignores=[]), "server-dashboard-read-only", "exec"), namespace)
    return namespace["dashboard"]


@pytest.mark.asyncio
@pytest.mark.parametrize("incomplete", [False, True])
async def test_real_server_dashboard_fee_and_profit_share_actual_dated_authority_without_writes(incomplete):
    from mongomock_motor import AsyncMongoMockClient
    db = AsyncMongoMockClient().dashboard_fee_regression
    await db.settings.insert_one({"user_id": "owner", "payment_methods": legacy(),
        "shipping_companies": [{"name": "carrier", "cost_per_order": 0}], "net_sales_config": {}})
    await db.unified_orders.insert_many([
        {**order(), "user_id": "owner", "total_product_cost": 10},
        {**order(order_number="actual", payment_fee_status="actual", actual_payment_fee=1, actual_payment_vat=.15),
         "user_id": "owner", "total_product_cost": 10},
        {**order(order_number="other-owner", total_amount=999), "user_id": "other"},
    ])
    before = {name: await db[name].find({}).to_list(100) for name in await db.list_collection_names()}
    result = await real_server_dashboard_without_bootstrap()(
        database=db, owner_id="owner", from_date="2026-11-01", to_date="2026-11-21", include_legacy_analyses=False,
        allow_self_heal=False, persist_settings=False,
        fee_context=context(policies=[policy(effective_to="2026-11-14")] if incomplete else [policy()]))
    after = {name: await db[name].find({}).to_list(100) for name in await db.list_collection_names()}
    assert after == before
    assert result["totals"]["total_sales"] == 200 and result["totals"]["total_orders"] == 2
    assert result["totals"]["payment_fees_complete"] is not incomplete
    if incomplete:
        assert result["totals"]["total_payment_fees"] is None
        assert result["totals"]["emkan_fees"] is None
        assert result["totals"]["net_profit"] is None
        assert result["payment_fee_authority"]["known_payment_fees_sar"] == 1.15
        assert result["totals"]["known_gateway_fees_sar"] == 1.15
        assert result["payment_breakdown"][0]["sub_methods"][0]["known_fee_amount_sar"] == 1.15
        assert result["payment_breakdown"][0]["fee_amount"] is None
    else:
        assert result["totals"]["total_payment_fees"] == result["totals"]["emkan_fees"] == 10.91
        assert result["totals"]["net_profit"] == 169.09
        assert result["payment_breakdown"][0]["fee_amount"] == 10.91


@pytest.mark.asyncio
async def test_actual_payment_identity_drives_electronic_subset_without_mutating_orders():
    from mongomock_motor import AsyncMongoMockClient
    db = AsyncMongoMockClient().dashboard_fee_identity
    await db.settings.insert_one({"user_id": "owner", "payment_methods": [{"name": "invalid unused", "commission_percent": "broken"}],
        "shipping_companies": [{"name": "carrier", "cost_per_order": 0}], "net_sales_config": {}})
    await db.unified_orders.insert_many([
        {**order(order_number=str(index), payment_method=method, actual_payment_method="mada", payment_fee_status="actual",
                  actual_payment_fee=1, actual_payment_vat=.15), "user_id": "owner", "total_product_cost": 0}
        for index, method in enumerate(("emkan", "mada"))])
    before = await db.unified_orders.find({}).to_list(100)
    result = await real_server_dashboard_without_bootstrap()(
        database=db, owner_id="owner", include_legacy_analyses=False, allow_self_heal=False, persist_settings=False, fee_context=context())
    assert await db.unified_orders.find({}).to_list(100) == before
    assert result["totals"]["electronic_net"] == 197.70
    assert result["totals"]["other_payment_fees"] == 2.30
    assert result["totals"]["electronic_net_breakdown"]["included_count"] == 2


@pytest.mark.asyncio
async def test_real_dashboard_keeps_edited_sale_original_fee_and_profit_without_database_writes():
    from mongomock_motor import AsyncMongoMockClient
    db = AsyncMongoMockClient().dashboard_edited_salla_commission
    await db.settings.insert_one({"user_id": "owner", "payment_methods": [],
        "shipping_companies": [{"name": "carrier", "cost_per_order": 0}], "net_sales_config": {}})
    source = edited_salla_order()
    source["raw_by_source"] = {"salla_direct": source.pop("_dashboard_fee_source")}
    source["total_product_cost"] = 10
    await db.unified_orders.insert_one(source)
    before = {name: await db[name].find({}).to_list(100) for name in await db.list_collection_names()}
    report = await real_server_dashboard_without_bootstrap()(
        database=db, owner_id="owner", from_date="2026-11-01", to_date="2026-11-21",
        include_legacy_analyses=False, allow_self_heal=False, persist_settings=False,
        fee_context=edited_salla_context())
    after = {name: await db[name].find({}).to_list(100) for name in await db.list_collection_names()}
    assert after == before
    assert report["totals"]["total_sales"] == 306.74
    assert report["totals"]["total_payment_fees"] == 5.85
    assert report["totals"]["other_payment_fees"] == 5.85
    assert report["totals"]["payment_fees_complete"] is True
    assert report["totals"]["payment_fees_estimated"] is True
    assert report["totals"]["net_profit"] == 290.89
    group, = report["payment_breakdown"]
    assert group["key"] == "salla" and group["fee_amount"] == 5.85
    assert group["sub_methods"][0]["fees_estimated"] is True
    assert group["sub_methods"][0]["fee_amount"] == 5.85


@pytest.mark.asyncio
async def test_unknown_excluded_electronic_fee_masks_only_before_filter_subtotal():
    from mongomock_motor import AsyncMongoMockClient
    db = AsyncMongoMockClient().dashboard_fee_status_subset
    await db.settings.insert_one({"user_id": "owner", "payment_methods": [],
        "shipping_companies": [{"name": "carrier", "cost_per_order": 0}], "net_sales_config": {}})
    await db.unified_orders.insert_many([
        {**order(order_number="unknown", payment_method="mada", order_status="cancelled"), "user_id": "owner", "total_product_cost": 0},
        {**order(order_number="known", payment_method="mada", payment_fee_status="actual", actual_payment_fee=1,
                  actual_payment_vat=.15), "user_id": "owner", "total_product_cost": 0}])
    result = await real_server_dashboard_without_bootstrap()(
        database=db, owner_id="owner", include_legacy_analyses=False, allow_self_heal=False, persist_settings=False, fee_context=context())
    assert result["totals"]["electronic_net"] == 98.85
    assert result["totals"]["other_payment_fees"] == 1.15
    assert result["totals"]["electronic_net_breakdown"]["fees_before_filter"] is None
    assert result["totals"]["electronic_net_breakdown"]["fees_after_filter"] == 1.15
    assert result["totals"]["total_payment_fees"] is None


def difference_order(method="tamara_installment", provider="tamara"):
    source = edited_salla_order()
    source.update(total_amount=110, payment_method=method)
    raw = source["_dashboard_fee_source"]
    raw.update(payment_method=method, amounts={"total": {"amount": 110, "currency": "SAR"}},
               payment_methods=[{"payment_method": method, "amount": "113.00",
                                 "transaction_reference": "single-payment"}])
    raw["payment_actions"] = {
        "refund_action": {"paid_amount": {"amount": 113, "currency": "SAR"},
            "refund_amount": {"amount": 3, "currency": "SAR"}, "has_refund_amount": True,
            "refunded_transactions": [], "pending_refund_amount": None},
        "remaining_action": {"paid_amount": {"amount": 113, "currency": "SAR"},
                             "has_remaining_amount": False, "remaining_amount": None},
    }
    terms = policy(provider=provider, id="saved-terms")
    if provider == "salla":
        terms["payment_method"] = method
    terms["components"][0].update(percentage="10", fixed_amount="0", vat_rate="0")
    return source, context(owner_id="owner", policies=[terms])


@pytest.mark.asyncio
@pytest.mark.parametrize("method,provider", [("tamara_installment", "tamara"), ("mada", "salla"),
    ("credit_card", "salla"), ("stc_pay", "salla"), ("EmkanInstallment", "emkan"), ("tabby_installment", "tabby")])
async def test_dashboard_exact_unexecuted_excess(method, provider):
    source, ctx = difference_order(method, provider)
    before = deepcopy(source)
    result = await dashboard_fee_breakdown([source], [], ctx)
    assert source == before
    assert result["payment_fees_complete"] and result["payment_fees_estimated"]
    assert result["total_payment_fees"] == 11
    assert result["payment_breakdown"][0]["total_sales"] == 110
    assert result["payment_fee_estimate_sources"][0]["paid_excess_amount"] == "3.00"


@pytest.mark.asyncio
@pytest.mark.parametrize("patch", [
    {"refund_amount": {"amount": 2, "currency": "SAR"}},
    {"refund_amount": {"amount": 3, "currency": "USD"}},
    {"paid_amount": {"amount": 110, "currency": "SAR"}},
    {"pending_refund_amount": {"amount": 3, "currency": "SAR"}},
    {"refunded_transactions": [{"amount": 3}]}, {"has_refund_amount": False},
])
async def test_dashboard_does_not_infer_refund_or_ignore_conflicts(patch):
    source, ctx = difference_order()
    source["_dashboard_fee_source"]["payment_actions"]["refund_action"].update(patch)
    assert not (await dashboard_fee_breakdown([source], [], ctx))["payment_fees_complete"]


@pytest.mark.asyncio
async def test_tabby_difference_uses_saved_average_only_for_missing_plan():
    source, ctx = difference_order("tabby_installment", "tabby")
    ctx["policies"][0]["plan_id"] = "p1"
    ctx["weekly_statement_averages"] = {"SAR": {"available": False, "operational_fallback": {
        "available": True, "profile": {"provider": "tabby", "native_currency": "SAR",
            "profile_id": "accepted", "principal_total": "100", "fee_variable_net_total": "5",
            "fee_fixed_net_total": "0", "eligible_sale_rows": 1, "rate_percent": "5",
            "vat_rate": "0"}}}}
    result = await dashboard_fee_breakdown([source], [], ctx)
    assert result["payment_fees_complete"] and result["total_payment_fees"] == 5.5
    evidence = result["payment_fee_estimate_sources"][0]
    assert evidence["basis"] == "operational_balance_average"
    assert evidence["paid_excess_amount"] == "3.00"


@pytest.mark.asyncio
@pytest.mark.parametrize("paid,changes,eligible", [
    ("109.94", {}, True),
    ("109.94", {"can_send_payment_link": True}, False),
    ("109.94", {"can_mark_as_paid": None}, False),
    ("109.94", {"has_remaining_amount": True}, False),
    ("109.94", {"remaining_amount": {"amount": "0.06", "currency": "SAR"}}, False),
    ("109.00", {}, False),
    ("108.99", {}, False),
])
async def test_closed_fractional_shortfall_is_estimate_only(paid, changes, eligible):
    source, ctx = difference_order()
    raw = source["_dashboard_fee_source"]
    raw["payment_methods"][0]["amount"] = paid
    actions = raw["payment_actions"]
    for action in actions.values():
        action["paid_amount"]["amount"] = paid
    actions["refund_action"].update(has_refund_amount=False, refund_amount={"amount": 0, "currency": "SAR"})
    actions["remaining_action"].update(can_send_payment_link=False, can_mark_as_paid=False)
    actions["remaining_action"].update(changes)
    before = deepcopy(source)
    result = await dashboard_fee_breakdown([source], [], ctx)
    assert source == before
    assert result["payment_fees_complete"] is eligible
    if eligible:
        assert result["payment_fees_estimated"] and result["total_payment_fees"] == 11
        assert result["payment_breakdown"][0]["total_sales"] == 110
        evidence, = result["payment_fee_estimate_sources"]
        assert evidence["paid_shortfall_amount"] == "0.06"
        assert "paid_excess_amount" not in evidence
    else:
        assert result["fee_review_reasons"] == ["provider_payment_amount_conflict"]


@pytest.mark.asyncio
async def test_unpriced_order_does_not_hide_99_independent_charges():
    paid = [order(order_number=str(i), user_id="owner", payment_fee_status="actual",
                  actual_payment_fee=1, actual_payment_vat=.15) for i in range(99)]
    missing = order(order_number="missing", user_id="owner")
    result = await dashboard_fee_breakdown([*paid, missing], [], context(owner_id="owner", policies=[]))
    assert not result["payment_fees_complete"]
    assert result["total_payment_fees"] == 113.85
    assert result["has_priced_orders"]
    row, = result["fee_observations"]
    assert row["order_number"] == "missing"
    assert row["actual_fee_sar"] is None and row["estimated_fee_sar"] is None
    assert row["paid_sar"] is None and row["difference_sar"] is None


@pytest.mark.asyncio
async def test_fee_observation_separates_actuals_and_estimates():
    source, ctx = difference_order()
    first = await dashboard_fee_breakdown([source], [], ctx)
    item, = first["fee_observations"]
    assert (item["order_sar"], item["paid_sar"], item["difference_sar"]) == (110, 113, 3)
    assert item["estimated_fee_sar"] == 11 and item["actual_fee_sar"] is None
    assert "single-payment" not in str(item)
    source.update(payment_fee_status="actual", actual_payment_fee=2, actual_payment_vat=.3)
    actual, = (await dashboard_fee_breakdown([source], [], ctx))["fee_observations"]
    assert actual["actual_fee_sar"] == 2.3 and actual["estimated_fee_sar"] is None
    source.update(user_id="foreign")
    assert (await dashboard_fee_breakdown([source], [], ctx))["fee_observations"] == []


def test_known_fees_and_provisional_profit_do_not_certify_cash_or_invent_costs():
    totals = dict(total_sales=200, total_shipping_cost=10, total_product_cost=40,
                  operating_expenses_total=8, total_ads_cost=20, ad_bank_commission_fees=2,
                  sales_currency_conversion_complete=True, product_cost_complete=True,
                  ads_spend_amount_available=True)
    children = [dict(fees_complete=True, fee_amount=3),
                dict(fees_complete=False, has_priced_orders=True, fee_amount=2),
                dict(fees_complete=False, has_priced_orders=False, fee_amount=0)]
    response = dict(totals=totals, dashboard_source="mezan_v2", financial_cohort={"complete": True},
                    payment_breakdown=[dict(key="salla", fee_amount=5, sub_methods=children)],
                    payment_fee_authority=dict(complete=False, reason_codes=["provider_payment_amount_conflict"],
                        known_payment_fees_sar=5, has_priced_orders=True, incomplete_buckets=["salla"]))
    for _ in range(2):
        enforce_dashboard_fee_completeness(response)
        assert totals["known_gateway_fees_sar"] == 5
        assert totals["profit_before_missing_fees_sar"] == 115
        assert totals["net_profit"] is totals["total_payment_fees"] is totals["expected_salla_transfer"] is None
        assert children[0]["fee_amount"] == 3
        assert children[1]["known_fee_amount_sar"] == 2 and children[1]["fee_amount"] is None
        assert children[2]["fee_amount"] is None and "known_fee_amount_sar" not in children[2]
    for key in ("product_cost_complete", "sales_currency_conversion_complete", "ad_bank_commission_fees",
                "total_shipping_cost", "ads_spend_amount_available"):
        broken = deepcopy(response)
        broken["totals"][key] = None
        assert "profit_before_missing_fees_sar" not in enforce_dashboard_fee_completeness(broken)["totals"]
    response["payment_fee_authority"]["has_priced_orders"] = False
    assert "known_gateway_fees_sar" not in enforce_dashboard_fee_completeness(response)["totals"]
