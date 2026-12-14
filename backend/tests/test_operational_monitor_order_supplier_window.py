"""Customer supplier receiving window regression tests, entirely offline."""
import pytest
from operational_monitor_order_supplier_window import customer_order_supplier_receipt_gaps

ALLOWED = ["تم المراجعه", "تم المراجعة", "قيد التنفيذ", "جاري التنفيذ", "reviewed", "processing"]


def line(kind="product", order_status="تم التنفيذ", **overrides):
    result = dict(owner_id="amasi", order_id="o1", item_id="line1",
                  supplier_id="supplier1", kind=kind,
                  order_status=order_status, required_quantity=1,
                  supplier_receipt_required=True, assigned_employee_id="employee1")
    result.update(overrides)
    return result


def acceptance(accepted_quantity=1, **overrides):
    result = dict(owner_id="amasi", order_id="o1", item_id="line1",
                  supplier_id="supplier1", acceptance_id="accept1",
                  accepted_quantity=accepted_quantity, state="confirmed")
    result.update(overrides)
    return result


def check(lines, received=(), *, orders_complete=True, acceptances_complete=True):
    return customer_order_supplier_receipt_gaps(
        lines, received, owner_id="amasi", allowed_receiving_statuses=ALLOWED,
        orders_complete=orders_complete, acceptances_complete=acceptances_complete,
        assignment_inventory_complete=True)


@pytest.mark.parametrize("state", ["تم المراجعه", "تم المراجعة", "قيد التنفيذ", "جاري التنفيذ", "reviewed", "processing"])
def test_unreceived_items_remain_in_allowed_supplier_receiving_window(state):
    assert check([line(order_status=state)])["findings"] == []


@pytest.mark.parametrize("kind", ["product", "service"])
@pytest.mark.parametrize("status", ["تم التنفيذ", "جاري التوصيل", "تم التوصيل", "completed"])
def test_unreceived_product_or_service_after_receiving_window_closed(kind, status):
    result = check([line(kind, status)])
    assert result["findings"][0]["status"] == "not_received"
    assert result["findings"][0]["missing_quantity"] == 1


def test_confirmed_supplier_acceptance_resolves_both_product_and_service():
    assert check([line(kind="service")], [acceptance()])["findings"] == []
    assert check([line(kind="product")], [acceptance()])["findings"] == []


def test_unconfirmed_supplier_acceptance_does_not_count():
    result = check([line()], [acceptance(state="pending")])
    assert result["findings"][0]["status"] == "not_received"


def test_partial_receipt_reports_only_missing_quantity():
    result = check([line(required_quantity=3)], [acceptance(accepted_quantity=2)])
    assert result["findings"][0]["missing_quantity"] == 1


def test_not_a_supplier_receiving_line_does_not_trigger():
    assert check([line(supplier_receipt_required=False)])["findings"] == []


@pytest.mark.parametrize("orders_complete,acceptances_complete", [(False,True),(True,False)])
def test_missing_source_coverage_is_review_only(orders_complete,acceptances_complete):
    result = check([line()], orders_complete=orders_complete,
                   acceptances_complete=acceptances_complete)
    assert result["findings"][0]["status"] == "needs_review"


def test_different_order_receipt_does_not_resolve_missing():
    assert check([line()], [acceptance(order_id="o2")])["findings"][0]["status"] == "not_received"


def test_duplicate_receipts_rejected():
    with pytest.raises(ValueError):
        check([line()], [acceptance(), acceptance()])


def test_unknown_policy_is_rejected_not_assumed():
    with pytest.raises(ValueError):
        customer_order_supplier_receipt_gaps([line()], [], owner_id="amasi",
            allowed_receiving_statuses=[])


def test_foreign_tenant_receipt_is_not_accepted():
    with pytest.raises(ValueError):
        check([line()], [acceptance(owner_id="other")])


@pytest.mark.parametrize("status", ["تم التنفيذ", "جاري التوصيل", "تم التوصيل"])
def test_unassigned_order_is_assignment_problem_not_supplier_missing_receipt(status):
    finding = check([line(order_status=status, assigned_employee_id=None)])["findings"][0]
    assert finding["status"] == "needs_review"
    assert finding["reason"] == "order_has_no_employee_assignment"


def test_unverified_assignment_inventory_does_not_prove_supplier_missing():
    result = customer_order_supplier_receipt_gaps(
        [line()], [], owner_id="amasi", allowed_receiving_statuses=ALLOWED,
        orders_complete=True, acceptances_complete=True,
        assignment_inventory_complete=False)
    assert result["findings"][0]["status"] == "needs_review"


def test_unrecognized_status_is_not_assumed_to_be_after_receiving_window():
    assert check([line(order_status="معلق")])["findings"] == []


def test_assignment_employee_presented_in_missing_receipt_finding():
    finding = check([line()])["findings"][0]
    assert finding["assigned_employee_id"] == "employee1"


def test_assignment_problem_is_separate_for_supplier_service():
    finding = check([line(kind="service", assigned_employee_id="")])["findings"][0]
    assert finding["reason"] == "order_has_no_employee_assignment"

from operational_monitor_order_supplier_window import reconcile_supplier_receipts_with_workflow_assignments


def workflow(employee_id="employee1", order_number="451"):
    return {"user_id": "amasi", "order_number": order_number,
            "last_preparation_assignment": {
                "batch_id": "batch1", "responsible_employee_id": employee_id}}


def workflow_line(**overrides):
    entry = line()
    entry["order_number"] = "451"
    return {**entry, **overrides}


def bound_check(lines, workflows, *, complete=True):
    return reconcile_supplier_receipts_with_workflow_assignments(
        lines, [], workflows, owner_id="amasi",
        allowed_receiving_statuses=ALLOWED,
        orders_complete=True, acceptances_complete=True,
        assignments_complete=complete)


def test_verified_mezan_preparation_workflow_assignment_finds_unreceived_line():
    result = bound_check([workflow_line(assigned_employee_id=None)], [workflow()])
    assert result["findings"][0]["status"] == "not_received"
    assert result["findings"][0]["assigned_employee_id"] == "employee1"


def test_no_workflow_assignment_reports_assignment_issue_separately():
    finding = bound_check([workflow_line(assigned_employee_id=None)], [])[ "findings"][0]
    assert finding["reason"] == "order_has_no_employee_assignment"


def test_workflow_assignment_unknown_coverage_is_review_not_proof():
    finding = bound_check([workflow_line(assigned_employee_id=None)], [], complete=False)["findings"][0]
    assert finding["reason"] == "employee_assignment_evidence_incomplete"


def test_wrong_order_number_cannot_satisfy_assignment():
    finding = bound_check([workflow_line(assigned_employee_id=None)], [workflow(order_number="452")])["findings"][0]
    assert finding["reason"] == "order_has_no_employee_assignment"


def test_inline_assignment_does_not_overrule_real_workflow():
    with pytest.raises(ValueError):
        bound_check([workflow_line(assigned_employee_id="employee2")], [workflow()])


def test_cross_tenant_workflow_assignment_rejected():
    another = workflow()
    another["user_id"] = "other"
    with pytest.raises(ValueError):
        bound_check([workflow_line(assigned_employee_id=None)], [another])


def test_multiple_assignment_rows_for_same_order_are_ambiguous():
    with pytest.raises(ValueError):
        bound_check([workflow_line(assigned_employee_id=None)], [workflow(), workflow()])
