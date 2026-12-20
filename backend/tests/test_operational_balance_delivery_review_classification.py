"""A pending delivery is not a fee failure; payment reviews stay with payment."""
from copy import deepcopy
from datetime import datetime

import pytest

from operational_balance_completeness import annotate_report_coverage
from operational_balance_service import report
from operational_delivery_register import POLICY, PREFIX
from test_operational_balance_financial_position import obligation, state_for, table
from operational_financial_position import build_financial_position
from test_operational_courier_dispatch import calculate, scenario


def driver_order(status, *, active=True):
    state, data = scenario(status=status)
    source = data["unified_orders"][0]
    raw = source["raw_by_source"]["salla_direct"]
    raw["shipping"].update(company="مندوب الرياض", company_code="mandoob_riyadh")
    source["salla_shipping_current"].update(company_name="مندوب الرياض", company_code="mandoob_riyadh")
    data["store_delivery_assignments"] = [{
        "user_id": "owner", "id": "assignment", "order_id": "100", "order_number": "10",
        "driver_id": "driver", "active": active, "status": status,
    }]
    return state, data


@pytest.mark.parametrize("status", ["out_for_delivery", "جاري التوصيل"])
def test_driver_still_in_transit_does_not_require_a_courier_dispatch_or_delivered_fee(status):
    state, data = driver_order(status)
    # The assignment writer uses native status keys even when Salla supplies Arabic.
    data["store_delivery_assignments"][0]["status"] = "out_for_delivery"
    before = deepcopy((state, data))
    result, sources = calculate(state, data)
    assert (state, data) == before
    assert not sources["dispatch_shipping_events"] and not sources["delivery_events"]
    assert not any(issue["code"] in {"operational_delivery_driver_assignment_required",
        "shipping_identity_or_rate_incomplete"} for issue in sources["issues"])
    assert not any(row.get("party_type") == "store_driver" and row.get("confirmed") != "0.00"
                   for row in result["engine"]["obligations"].values())
    assert result["movements"] == state["movements"]


@pytest.mark.parametrize("conflict", ["order_id", "assignment_status", "assignment_id", "driver_id",
    "blank_assignment_id", "blank_driver_id", "duplicate_assignment_id", "active_unknown"])
def test_only_an_exact_active_delivery_binding_can_suppress_an_unearned_fee_warning(conflict):
    state, data = driver_order("out_for_delivery")
    assignment = data["store_delivery_assignments"][0]
    if conflict == "order_id": assignment["order_id"] = "other-order"
    elif conflict == "assignment_status": assignment["status"] = "canceled"
    elif conflict == "assignment_id": assignment["id"] = ""
    elif conflict == "driver_id": assignment["driver_id"] = ""
    elif conflict == "blank_assignment_id": assignment["id"] = " "
    elif conflict == "blank_driver_id": assignment["driver_id"] = " "
    elif conflict == "active_unknown": assignment["active"] = None
    else: data["store_delivery_assignments"].append({**assignment, "order_id":"other", "order_number":"other"})
    before = deepcopy((state, data))
    result, sources = calculate(state, data)
    assert any(i["code"] == "shipping_identity_or_rate_incomplete" for i in sources["issues"])
    assert (state, data) == before
    assert not any(row.get("party_type") == "store_driver" and row.get("confirmed") != "0.00"
                   for row in result["engine"]["obligations"].values())


@pytest.mark.parametrize("status", ["canceled", "cancelled", "ملغي"])
def test_cancellation_before_any_delivery_does_not_invent_a_missing_shipping_fee(status):
    state, data = driver_order(status, active=False)
    result, sources = calculate(state, data)
    assert not any(issue["code"] == "shipping_identity_or_rate_incomplete" for issue in sources["issues"])
    assert not sources["delivery_events"] and not sources["dispatch_shipping_events"]
    assert not result["engine"].get("delivery_register", {}).get(PREFIX + "100")
    assert result["movements"] == state["movements"]


@pytest.mark.parametrize("carrier", ["mandoob_riyadh", "mandoob", "pickup"])
def test_canceled_internal_delivery_with_old_completion_is_not_an_external_courier_failure(carrier):
    from operational_courier_transitions import COMPLETED_PROOF
    state, data = driver_order("canceled", active=False)
    current = data["unified_orders"][0]["salla_shipping_current"]
    current.update(company_code=carrier, status="canceled", active=False)
    current[COMPLETED_PROOF] = {"target_status": "completed"}
    before = deepcopy((state, data))
    result, sources = calculate(state, data)
    assert not any(i["code"] in {"operational_delivery_shipment_inactive",
        "shipping_identity_or_rate_incomplete"} for i in sources["issues"])
    assert not sources["completed_shipping_events"] and not sources["delivery_events"]
    assert (state, data) == before and result["movements"] == state["movements"]


def test_payment_statement_conflict_does_not_become_a_delivery_or_collection_failure():
    state = state_for()
    obligation(state, "shipping:100", "shipping", "store_driver", "12.00", party="driver")
    state["engine"]["delivery_register"] = {POLICY: {}, PREFIX + "100": {
        "order_id": "100", "order_number": "10", "party_type": "store_driver",
        "party_id": "driver", "current_status": "delivered", "current_status_name": "تم التوصيل",
    }}
    issue = {"code": "provider_statement_identity_conflict", "source_id": "provider:100",
             "order_number": "10", "scope": "provider_payment", "providers": []}
    state["engine"]["issues"] = [issue]
    before = deepcopy(state)
    result = build_financial_position(state)
    driver, = table(result, "drivers")["rows"]
    assert driver["pending_orders"] == 0 and driver["delivered_orders"] == 1
    assert driver["payable"] == "12.00"
    assert table(result, "providers")["complete"] is False
    projected = annotate_report_coverage(report(state))
    party, = [row for row in projected["parties"] if row["party_type"] == "store_driver"]
    assert party["pending_orders"] == 0 and party["delivered_orders"] == 1
    assert issue in projected["issues"]
    assert state == before


def test_driver_fee_guidance_identifies_missing_earning_without_changing_the_conflict_gate():
    from operational_shipping_fee_review import DriverEarnings, review_action
    from test_operational_balance_verified_shipping_fees import fixture
    from test_operational_balance_delivery_cutover import START, NOW
    data = fixture()
    data["store_delivery_driver_earnings"] = []
    assignment = data["store_delivery_assignments"][0]
    order = dict(id="100", order_number="10", created_at="2026-10-06T09:00:00+00:00", currency="SAR")
    checker = DriverEarnings(data, "owner", {}, datetime.fromisoformat(START), datetime.fromisoformat(NOW))
    before = deepcopy(data)
    evidence, reason = checker.check(assignment, order, None, 0)
    assert reason == "driver_fee_evidence_conflict"
    assert "سجل استحقاق الأجرة الأصلي غير موجود" in review_action(reason, evidence)
    assignment.update(status="out_for_delivery", delivered_at=None)
    evidence, reason = checker.check(assignment, order, None, 0)
    assert reason == "driver_fee_evidence_conflict"
    assert "إسناد المندوب لم يؤكد التسليم" in review_action(reason, evidence)
    assert before["store_delivery_driver_earnings"] == data["store_delivery_driver_earnings"] == []


def test_successful_driver_earning_keeps_its_existing_immutable_proof_shape():
    from test_operational_balance_verified_shipping_fees import fixture, calculated
    result = calculated(fixture())
    original = result["engine"]["facts"]["native_driver_earning:100"]
    assert not {"assignment_status", "native_earning_count"}.intersection(original)
    assert calculated(fixture(), result)["engine"]["facts"]["native_driver_earning:100"] == original
