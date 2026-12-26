"""Qualified native costs reach contribution math without upgrading profit scope."""
from copy import deepcopy
from decimal import Decimal
import json

import pytest

from mezan_mcp.ads_decision_profit import order_facts, product_summary
from tests.test_mezan_mcp_ads_order_cost_evidence import h, mongo_uri, current_order, read, records


def order():
    return {"user_id": "owner", "order_number": "current", "order_id": "current-order", "order_status": "delivered",
        "currency": "SAR", "original_currency": "SAR", "total_amount": 460, "total_amount_sar": 460, "tax": 60,
        "payment_fee_status": "actual", "actual_payment_fee": 0, "actual_payment_vat": 0,
        "profit_facts": {"known": True, "revenue_sar": 460, "shipping_sar": 0, "fees_sar": 0,
            "net_profit_sar": 999, "direct_operating_expenses_complete": True, "direct_operating_expenses_sar": 0},
        "products": [{"product_id": "first", "sku": "SKU-A", "quantity": 2, "total_price": 230},
                     {"product_id": "second", "sku": "SKU-B", "quantity": 1, "total_price": 230}]}


def costs():
    return [{"historical_cost_verified": True, "mezan_cost_complete": True, "calculation_cost_available": True,
             "line_total": value, "cost_authority": "order_snapshot", "cost_stage": "actual"} for value in (100, 60)]


def packet():
    return {"source_revision": {"owner_id": "owner", "revision": 9, "status": "active"}, "gaps": [],
        "shipping": {"complete": True, "source": "accounting_shipping_native:verified_unreversed_journal",
            "amount_sar": "20.00", "known_subtotal_sar": "20.00", "expense_net_sar": "20.00",
            "input_vat_sar": "3.00", "gross_payable_sar": "23.00", "gaps": []},
        "payment": {"complete": True, "source": "dashboard_operational_statement_fees:accepted_actual_events",
            "amount_sar": "11.50", "known_subtotal_sar": "11.50", "fee_net_sar": "10.00", "fee_vat_sar": "1.50", "gaps": []}}


def fact(evidence, *, source=None, lines=None, category="confirmed"):
    return order_facts(source if source is not None else order(), lines if lines is not None else costs(), {}, {}, category,
        native_cost_evidence=evidence)


def test_qualified_expense_and_fee_components_are_deducted_once_without_final_profit():
    result = fact(packet())
    # 460 sales -60 explicit sales VAT -160 actual goods -20 shipping expense
    # -10 payment net fee -1.50 explicit payment VAT = 208.50 native margin.
    # Shipping input VAT 3 and gross payable 23 are disclosures, not new costs.
    assert result["order_margin_before_shared_operating_expenses_sar"] == 208.5
    assert result["native_order_margin_complete"] is True
    assert result["shipping_cost_sar"] == 20
    assert result["payment_fees_sar"] == 11.5
    assert result["payment_fee_net_sar"] == 10 and result["payment_fee_vat_sar"] == 1.5
    assert sum(Decimal(str(row["order_margin_before_shared_operating_expenses_sar"])) for row in result["products"]) == Decimal("208.50")
    assert result["products"][0]["order_margin_before_shared_operating_expenses_sar"] == 84.25
    assert result["products"][1]["order_margin_before_shared_operating_expenses_sar"] == 124.25
    proof = result["cost_component_provenance"]
    assert proof["shipping"]["input_vat_sar"] == 3 and proof["shipping"]["gross_payable_sar"] == 23
    assert proof["revision"] == 9
    assert result["direct_operating_expenses_sar"] is None
    assert result["execution_cost_sar"] is None
    assert result["profit_before_ads_sar"] is None and result["profit_after_ads_sar"] is None and not result["complete"]
    assert result["expense_coverage_gaps"] == ["direct_operating_expense_coverage_unproven", "shared_operating_expenses_not_allocated"]
    for row in product_summary([result], {}):
        assert row["native_order_margin_complete"] is True
        assert row["break_even_cpa_sar"] is None and row["target_cpa_sar"] is None and row["complete"] is False


@pytest.mark.parametrize("vat", ["0.00", "1.50", None])
def test_only_explicit_qualified_payment_vat_is_an_amount(vat):
    evidence = packet()
    evidence["payment"].update(fee_vat_sar=vat, amount_sar="10.00" if vat == "0.00" else "11.50")
    result = fact(evidence)
    assert result["payment_fee_vat_sar"] == (None if vat is None else float(vat))
    assert result["order_margin_before_shared_operating_expenses_sar"] == (None if vat is None else 210 - float(vat))
    assert result["profit_before_ads_sar"] is None


def test_complete_zero_shipping_and_payment_are_not_missing_costs():
    evidence = packet()
    evidence["shipping"].update(amount_sar="0.00", known_subtotal_sar="0.00", expense_net_sar="0.00", input_vat_sar="0.00", gross_payable_sar="0.00")
    evidence["payment"].update(amount_sar="0.00", known_subtotal_sar="0.00", fee_net_sar="0.00", fee_vat_sar="0.00")
    result = fact(evidence)
    assert result["order_margin_before_shared_operating_expenses_sar"] == 240
    assert result["shipping_cost_sar"] == result["payment_fees_sar"] == 0
    assert not result["margin_missing_data"]


def test_qualified_fee_net_and_vat_reconcile_per_line_at_halalas():
    evidence = packet()
    evidence["payment"].update(amount_sar="0.02", known_subtotal_sar="0.02", fee_net_sar="0.01", fee_vat_sar="0.01")
    result = fact(evidence)
    assert result["order_margin_before_shared_operating_expenses_sar"] == 219.98
    assert sum(Decimal(str(row["payment_fees_sar"])) for row in result["products"]) == Decimal("0.02")
    for row in result["products"]:
        assert Decimal(str(row["payment_fees_sar"])) == Decimal(str(row["payment_fee_net_sar"])) + Decimal(str(row["payment_fee_vat_sar"]))
    assert sum(Decimal(str(row["order_margin_before_shared_operating_expenses_sar"])) for row in result["products"]) == Decimal("219.98")


@pytest.mark.parametrize("tax,expected", [(0, 268.5), (None, None)])
def test_qualified_costs_do_not_infer_missing_sales_vat_as_zero(tax, expected):
    source = order(); source["tax"] = tax
    result = fact(packet(), source=source)
    assert result["order_margin_before_shared_operating_expenses_sar"] == expected
    if tax is None:
        assert "sales_vat_missing" in result["margin_missing_data"]


def test_qualified_shipping_and_payment_do_not_make_an_empty_product_set_complete():
    source = order(); source["products"] = []
    result = fact(packet(), source=source, lines=[])
    assert result["order_margin_before_shared_operating_expenses_sar"] is None
    assert result["native_order_margin_complete"] is False
    assert product_summary([result], {}) == []


@pytest.mark.parametrize("name", ["shipping", "payment"])
def test_partial_or_missing_proof_never_falls_back_to_raw_zero_or_saved_revenue_facts(name):
    evidence = packet()
    evidence[name].update(complete=False, amount_sar=None, known_subtotal_sar="5.00",
        gaps=["native_shipping_component_set_not_certified"] if name == "shipping" else ["native_imported_zero_vat_column_provenance_unavailable"])
    result = fact(evidence)
    assert result["shipping_cost_sar" if name == "shipping" else "payment_fees_sar"] is None
    assert result["order_margin_before_shared_operating_expenses_sar"] is None
    assert result["cost_component_provenance"][name]["known_subtotal_sar"] == 5
    assert result["native_order_margin_complete"] is False
    if name == "payment":
        assert result["payment_fee_net_sar"] is None and result["payment_fee_vat_sar"] is None
    assert result["profit_before_ads_sar"] is None


@pytest.mark.parametrize("evidence", [{}, [], "unqualified"])
def test_supplied_empty_or_wrong_shape_evidence_does_not_enable_legacy_fallback(evidence):
    result = fact(evidence)
    assert result["shipping_cost_sar"] is None and result["payment_fees_sar"] is None
    assert result["direct_operating_expenses_sar"] is None and not result["native_order_margin_complete"]


@pytest.mark.parametrize("change", ["wrong_source", "truthy_complete", "fee_identity", "shipping_identity", "nan", "nested", "subhalala", "missing_revision", "inactive_revision"])
def test_contradictory_or_unqualified_component_cannot_reach_margin(change):
    evidence = packet()
    if change == "wrong_source": evidence["payment"]["source"] = "saved_order_financial_fact"
    elif change == "truthy_complete": evidence["payment"]["complete"] = 1
    elif change == "fee_identity": evidence["payment"]["amount_sar"] = "99.00"
    elif change == "shipping_identity": evidence["shipping"]["gross_payable_sar"] = "20.00"
    elif change == "nan": evidence["shipping"]["amount_sar"] = "NaN"
    elif change == "nested": evidence["payment"]["fee_vat_sar"] = {"amount": "1.50"}
    elif change == "subhalala": evidence["payment"]["fee_vat_sar"] = "1.501"
    elif change == "missing_revision": evidence.pop("source_revision")
    else: evidence["source_revision"]["status"] = "pending"
    result = fact(evidence)
    assert result["order_margin_before_shared_operating_expenses_sar"] is None
    assert result["profit_before_ads_sar"] is None


def test_native_aggregate_fee_has_no_inferred_recoverable_input_vat():
    evidence = packet()
    evidence["shipping"].update(source="operational_balance_engine:frozen_confirmed_shipping",
        amount_sar="23.00", expense_net_sar=None, input_vat_sar=None, gross_payable_sar="23.00")
    result = fact(evidence)
    assert result["shipping_cost_sar"] == 23
    assert result["order_margin_before_shared_operating_expenses_sar"] == 205.5
    proof = result["cost_component_provenance"]["shipping"]
    assert proof["input_vat_sar"] is None and proof["expense_net_sar"] is None
    assert proof["vat_treatment"] == "native_recorded_aggregate_fee_no_separate_input_vat_assertion"


def test_independent_current_import_cost_keeps_its_limited_scope_and_state_gap():
    evidence = packet()
    evidence["payment"]["source"] = "settlements_import:consolidated_exact_current_file_rows"
    evidence["gaps"] = ["native_state_selected_roots_capacity"]
    result = fact(evidence)
    assert result["order_margin_before_shared_operating_expenses_sar"] == 208.5
    proof = result["cost_component_provenance"]
    assert proof["source_coverage_gaps"] == ["native_state_selected_roots_capacity"]
    assert proof["payment"]["proof_scope"] == "last_native_import_file_matching_current_actual_fields;not_full_payment_timeline"
    assert result["sources"]["payment_fees"] == "settlements_import:consolidated_exact_current_file_rows"


def test_provenance_allows_only_fixed_strings_revision_numeric_details_and_gap_codes():
    evidence = packet()
    secret = "DO-NOT-EMIT-INTERNAL-REF"
    evidence["source_revision"]["owner_id"] = secret
    evidence.update(order_id=secret, legacy_fallback={"source": secret}, gaps=[secret])
    for name in ("shipping", "payment"):
        evidence[name].update(file_id=secret, source_entry_ids=[secret], source_event_keys=[secret], event_id=secret,
            evidence_id=secret, txn_group_id=secret, proof_scope=secret, vat_treatment=secret, raw_payload={"token": secret})
    result = fact(evidence)
    assert secret not in json.dumps(result)
    assert result["cost_component_provenance"]["source_coverage_gaps"] == ["native_cost_evidence_review_required"]
    assert result["order_margin_before_shared_operating_expenses_sar"] == 208.5
    evidence["payment"]["source"] = secret
    evidence["payment"]["gaps"] = [secret, {"token": secret}]
    result = fact(evidence)
    assert secret not in json.dumps(result)
    assert result["payment_fees_sar"] is None


@pytest.mark.parametrize("field,category", [("actual_partial_refund_amount", "confirmed"), ("actual_refund_amount", "confirmed"),
    ("pending_refund_amount", "confirmed"), (None, "refunded"), (None, "cancelled"), (None, "pending")])
def test_qualified_actual_components_do_not_reconstruct_refund_or_unconfirmed_profit(field, category):
    source = order()
    if field: source[field] = 40
    result = fact(packet(), source=source, category=category)
    assert result["shipping_cost_sar"] == 20 and result["payment_fees_sar"] == 11.5
    assert result["order_margin_before_shared_operating_expenses_sar"] is None
    assert result["profit_before_ads_sar"] is None and not result["confirmed"]
    assert "refund_cost_reconciliation_required" in result["missing_data"] if field or category in {"refunded", "cancelled"} else "order_not_confirmed" in result["missing_data"]


def test_qualified_signed_payment_adjustment_is_exposed_once_but_refund_margin_stays_unknown():
    evidence = packet()
    evidence["payment"].update(amount_sar="-2.30", fee_net_sar="-2.00", fee_vat_sar="-0.30")
    source = order(); source["actual_partial_refund_amount"] = 40
    result = fact(evidence, source=source)
    assert result["payment_fees_sar"] == -2.3 and result["payment_fee_vat_sar"] == -0.3
    assert sum(Decimal(str(row["payment_fees_sar"])) for row in result["products"]) == Decimal("-2.30")
    assert result["order_margin_before_shared_operating_expenses_sar"] is None


def test_omitting_optional_evidence_preserves_existing_internal_arithmetic():
    source = order()
    legacy = order_facts(source, costs(), {}, {}, "confirmed")
    explicit_none = fact(None, source=source)
    assert legacy == explicit_none
    assert legacy["profit_before_ads_sar"] == 240
    assert "cost_component_provenance" not in legacy
    assert fact({}, source=source)["profit_before_ads_sar"] is None


@pytest.mark.asyncio
async def test_actual_native_reader_packet_drives_margin_without_source_mutation(h):
    source = current_order()
    source["products"] = [{"product_id": "actual", "quantity": 1, "total_price": 100}]
    source["profit_facts"] = {"known": True, "revenue_sar": 100, "shipping_sar": 0, "fees_sar": 0,
        "direct_operating_expenses_complete": True, "direct_operating_expenses_sar": 0}
    before = await records(h[0])
    evidence = (await read(h, orders=[source]))["orders"]["one"]
    line = {**costs()[0], "line_total": 40}
    result = fact(evidence, source=source, lines=[line])
    assert result["order_margin_before_shared_operating_expenses_sar"] == 39.95
    assert result["payment_fee_vat_sar"] == 1.05 and result["shipping_cost_sar"] == 12
    assert result["profit_before_ads_sar"] is None
    assert await records(h[0]) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", [False, True])
async def test_actual_reader_explicit_zero_differs_from_unverified_raw_zero(h, missing):
    from tests.test_dashboard_operational_statement_fees import accept, accepted_event
    from operational_balance_store import STATES
    state = deepcopy(h[1])
    event = accepted_event(state, fee="0.00", vat="0.00", total="0.00")
    if missing: event.pop("fee_vat")
    accept(state, event)
    await h[0][STATES].replace_one({"_id": state["owner_id"]}, state)
    source = current_order()
    source.update(payment_fee_status="actual", actual_payment_fee=0, actual_payment_vat=0,
        products=[{"product_id": "actual", "quantity": 1, "total_price": 100}],
        profit_facts={"known": True, "revenue_sar": 100, "fees_sar": 0})
    evidence = (await read((h[0], state), orders=[source]))["orders"]["one"]
    result = fact(evidence, source=source, lines=[{**costs()[0], "line_total": 40}])
    assert result["payment_fees_sar"] == (None if missing else 0)
    assert result["order_margin_before_shared_operating_expenses_sar"] == (None if missing else 48)
    assert result["profit_before_ads_sar"] is None
