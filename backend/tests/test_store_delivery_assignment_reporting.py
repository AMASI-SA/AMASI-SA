from store_delivery_reassignment_routes import (
    _assignment_status_filter,
    _delivery_duration_report,
)


def test_current_status_maps_to_active_delivery_states():
    assert _assignment_status_filter("current") == {
        "$in": ["assigned", "out_for_delivery"]
    }


def test_delivery_duration_report_uses_actual_recorded_start_not_assignment():
    rows = [
        {
            "assigned_at": "2026-08-22T00:00:00+00:00",
            "out_for_delivery_at": "2026-08-22T03:30:00+03:00",
            "delivered_at": "2026-08-22T01:00:00+00:00",
        },
        {
            "assigned_at": "2026-08-22T00:00:00Z",
            "out_for_delivery_at": "2026-08-22T01:00:00Z",
            "delivered_at": "2026-08-22T03:00:00Z",
        },
    ]

    assert _delivery_duration_report(rows) == {
        "duration_basis": "recorded_pickup_to_delivery",
        "duration_excluded_count": 0,
        "measured_count": 2,
        "average_delivery_seconds": 4500.0,
        "fastest_delivery_seconds": 1800.0,
        "longest_delivery_seconds": 7200.0,
    }


def test_delivery_duration_report_ignores_missing_invalid_and_reversed_times():
    rows = [
        {"assigned_at": None, "delivered_at": "2026-08-22T01:00:00Z"},
        {"assigned_at": "bad", "delivered_at": "2026-08-22T01:00:00Z"},
        {
            "assigned_at": "2026-08-22T02:00:00Z",
            "delivered_at": "2026-08-22T01:00:00Z",
        },
    ]

    assert _delivery_duration_report(rows) == {
        "duration_basis": "recorded_pickup_to_delivery",
        "duration_excluded_count": 3,
        "measured_count": 0,
        "average_delivery_seconds": None,
        "fastest_delivery_seconds": None,
        "longest_delivery_seconds": None,
    }


def test_delivery_duration_excludes_missing_ambiguous_zero_future_and_reversed_pickup():
    base = {"assigned_at": "2026-08-22T00:00:00Z",
            "out_for_delivery_at": "2026-08-22T02:00:00Z",
            "delivered_at": "2026-08-22T02:00:25Z"}
    invalid = [
        {"out_for_delivery_at": None},
        {"out_for_delivery_at": "2026-08-22T02:00:00"},
        {"out_for_delivery_at": "2026-08-21T23:00:00Z"},
        {"delivered_at": "2026-08-22T02:00:00Z"},
        {"delivered_at": "2099-01-01T00:00:00Z"},
        {"delivered_at": "2026-08-22T01:59:59Z"},
    ]
    rows = [base, *[{**base, **patch} for patch in invalid]]
    assert _delivery_duration_report(rows) == {
        "duration_basis": "recorded_pickup_to_delivery", "duration_excluded_count": 6,
        "measured_count": 1, "average_delivery_seconds": 25.0,
        "fastest_delivery_seconds": 25.0, "longest_delivery_seconds": 25.0,
    }


def test_duration_accepts_bson_utc_and_explicit_riyadh_offset():
    from datetime import datetime, timezone
    rows = [{"assigned_at": datetime(2026, 8, 22),
             "out_for_delivery_at": datetime(2026, 8, 22, 1, tzinfo=timezone.utc),
             "delivered_at": "2026-08-22T05:00:00+03:00"}]
    assert _delivery_duration_report(rows)["average_delivery_seconds"] == 3600.0
