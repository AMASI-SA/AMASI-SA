from datetime import datetime, timezone
from store_delivery_waiting_queue import START, build_item, candidate_query, eligible


def sample():
    return {"user_id": "owner", "order_number": "3001", "order_id": "42",
        "order_status": "completed", "order_status_slug": "completed",
        "shipping_company": "مندوب جدة", "shipping_company_code": 0,
        "raw_by_source": {"salla_direct": {"id": "42", "reference_id": "3001",
            "status": "completed"}}}


def test_queue_uses_current_courier_and_no_active_custody():
    row = sample()
    assert eligible(row, {}, set(), set(), "owner")
    assert not eligible(row, {}, {"42"}, set(), "owner")
    assert not eligible(row, {}, set(), {"3001"}, "owner")
    assert not eligible(row, {"store_courier_assignee_id": "employee"}, set(), set(), "owner")
    assert not eligible(row, {"store_courier_assignment_state": "delivered"}, set(), set(), "owner")
    assert not eligible(row, {"carrier_handoff_employee_id": "employee"}, set(), set(), "owner")
    assert not eligible(row, {}, set(), set(), "other")
    assert not eligible({**row, "shipping_company": "SMSA", "shipping_company_code": 1}, {}, set(), set(), "owner")
    assert not eligible({**row, "order_status_slug": "cancelled"}, {}, set(), set(), "owner")
    assert not eligible({**row, "g47_salla_snapshot": {"requires_authoritative_refresh": True}}, {}, set(), set(), "owner")


def test_fixed_execution_cutoff_and_unknown_are_not_creation_date(monkeypatch):
    import store_delivery_waiting_queue as module
    end = datetime(2026, 12, 3, tzinfo=timezone.utc)
    row = sample()
    assert START.isoformat() == "2026-10-31T21:00:00+00:00"
    assert "order_date" not in str(candidate_query("owner"))
    monkeypatch.setattr(module, "execution_time", lambda *a: None)
    assert build_item(row, [], end) == (None, True)
    monkeypatch.setattr(module, "execution_time", lambda *a: datetime(2026, 10, 31, 20, 59, tzinfo=timezone.utc))
    assert build_item(row, [], end) == (None, False)
    monkeypatch.setattr(module, "execution_time", lambda *a: START)
    item, uncertain = build_item(row, [], end)
    assert item == {"order_number": "3001", "courier_name": "مندوب جدة", "executed_at": START.isoformat()}
    assert not uncertain
