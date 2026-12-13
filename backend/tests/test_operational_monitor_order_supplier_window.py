"""Customer supplier receiving window regression tests, entirely offline."""
import pytest
from operational_monitor_order_supplier_window import customer_order_supplier_receipt_gaps

ALLOWED = ["تم المراجعه", "تم المراجعة", "قيد التنفيذ", "جاري التنفيذ", "reviewed", "processing"]


def line(kind="product", order_status="تم التنفيذ", **overrides):
    result = dict(owner_id="amasi", order_id="o1", item_id="line1",
                  supplier_id="supplier1", kind=kind,
                  order_status=order_status, required_quantity=1,
                  supplier_receipt_required=True)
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
        orders_complete=orders_complete, acceptances_complete=acceptances_complete)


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
