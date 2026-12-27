"""Synthetic sparse-intake regressions; original order age controls eligibility."""
from copy import deepcopy
from datetime import datetime, timezone

import pytest

from operational_delivery_evidence import _instant, created_after_start_delivery
from operational_delivery_register import observe
from orders_db import _merge_into, _merge_salla_raw_snapshot
from salla_integration.sync import _salla_order_to_doc


START = "2026-11-01T00:00:00+03:00"
END = "2026-12-27T12:00:00+03:00"
CREATED = "2026-11-05T08:10:00+03:00"
MISSING = object()


def source(**fields):
    return {"id": 901, "reference_id": "SYNTH-CREATION-901", **fields}


@pytest.mark.parametrize("field", ["date", "created_at", "order_date"])
@pytest.mark.parametrize("empty", [MISSING, None, "", {}, []], ids=["omitted", "null", "blank", "object", "array"])
def test_sparse_refresh_retains_the_original_creation_clock(field, empty):
    previous = source(**{field: CREATED}, status={"slug": "delivering"})
    incoming = source(status={"slug": "delivered"}, updated_at="2026-12-26T10:00:00Z", paid_amount=0)
    if empty is not MISSING:
        incoming[field] = empty
    originals = deepcopy((previous, incoming))

    merged = _merge_salla_raw_snapshot(previous, incoming)

    assert _instant(merged.get(field)) == _instant(CREATED)
    assert merged["status"] == incoming["status"]
    assert merged["updated_at"] == incoming["updated_at"]
    assert merged["paid_amount"] == 0
    assert (previous, incoming) == originals


def test_nested_date_keeps_its_zone_without_replaying_old_update_metadata():
    previous = source(date={"date": "2026-11-05 08:10:00", "timezone": "Asia/Riyadh",
                            "timezone_type": 3, "updated": "2026-11-06T00:00:00Z"})
    incoming = source(status="delivered", date={"updated": "2026-12-26T10:00:00Z"})

    merged = _merge_salla_raw_snapshot(previous, incoming)

    assert _instant(merged["date"]) == _instant(CREATED)
    assert merged["date"]["updated"] == incoming["date"]["updated"]
    assert merged["date"]["timezone_type"] == 3


def test_same_creation_text_does_not_lose_its_source_timezone():
    previous = source(date={"date": "2026-11-05 08:10:00", "timezone": "Asia/Riyadh", "timezone_type": 3})
    incoming = source(date={"date": "2026-11-05 08:10:00"}, status="delivered")
    merged = _merge_salla_raw_snapshot(previous, incoming)
    assert _instant(merged["date"]) == _instant(CREATED)


def test_scalar_and_raw_creation_evidence_stay_in_agreement_after_light_refresh():
    full = source(date={"date": "2026-11-05 08:10:00", "timezone": "Asia/Riyadh"}, status="delivered")
    existing = _merge_into({}, _salla_order_to_doc(full), "salla_direct")
    light = source(status="delivered", updated_at="2026-12-26T10:00:00Z")
    scalars = _merge_into(existing, _salla_order_to_doc(light), "salla_direct")
    raw = _merge_salla_raw_snapshot(full, light)

    assert scalars["order_date"] == "2026-11-05"
    assert scalars["order_date_raw"] == "2026-11-05 08:10:00"
    assert created_after_start_delivery(raw, START, END) is True


@pytest.mark.parametrize("created,received,eligible", [
    ("2026-10-28T08:10:00+03:00", "2026-11-20T10:00:00+03:00", False),
    ("2026-10-31T08:10:00+03:00", "2026-12-08T10:00:00+03:00", False),
    (CREATED, "2026-11-20T10:00:00+03:00", True),
])
def test_operational_register_keeps_original_order_age_despite_later_native_delivery(created, received, eligible):
    original = source(date=created, status="delivered")
    update = source(status="delivered", updated_at=received,
                    shipping={"company_name": "مندوب الرياض", "cost": 20})
    raw = _merge_salla_raw_snapshot(original, update)
    assignment = {"id": "synthetic-assignment", "user_id": "owner", "driver_id": "driver",
                  "order_id": "901", "order_number": "SYNTH-CREATION-901",
                  "status": "delivered", "delivered_at": received}

    row = observe({}, raw, _instant(START), _instant(END), [], [assignment], {}, {})

    assert (row is not None) is eligible
    if row:
        assert row["party_id"] == "driver"
        assert _instant(row["order_created_at"]) == _instant(created)
    assert raw["shipping"]["cost"] == 20


@pytest.mark.parametrize("change", [{"id": 902}, {"reference_id": "SYNTH-OTHER"}])
def test_creation_is_not_transplanted_across_conflicting_native_identity(change):
    previous = source(date=CREATED)
    incoming = source(status="delivered") | change
    assert "date" not in _merge_salla_raw_snapshot(previous, incoming)


def test_an_explicit_new_creation_value_keeps_existing_refresh_semantics():
    original = source(date=CREATED)
    incoming = source(date="2026-11-06T08:10:00+03:00", status="delivered")
    assert _merge_salla_raw_snapshot(original, incoming)["date"] == incoming["date"]


def test_native_bson_creation_is_retained_without_replacing_it_with_now():
    created = datetime(2026, 11, 5, 5, 10, tzinfo=timezone.utc)
    merged = _merge_salla_raw_snapshot(source(created_at=created), source(status="delivered"))
    assert merged["created_at"] == created


def test_repeated_light_updates_keep_creation_and_only_current_update_metadata():
    original = source(date={"date": "2026-11-05 08:10:00", "timezone": "Asia/Riyadh",
                            "updated": "2026-11-06T00:00:00Z"})
    merged = original
    for day in range(10, 20):
        updated = f"2026-12-{day}T10:00:00Z"
        merged = _merge_salla_raw_snapshot(merged, source(status="delivered", updated_at=updated))
        assert _instant(merged["date"]) == _instant(CREATED)
        assert merged["updated_at"] == updated
        assert "updated" not in merged["date"]


def test_a_new_zone_without_a_creation_clock_cannot_validate_an_old_ambiguous_clock():
    previous = source(date={"date": "2026-11-05 08:10:00"})
    incoming = source(date={"timezone": "UTC", "updated": "2026-12-26T10:00:00Z"})
    merged = _merge_salla_raw_snapshot(previous, incoming)
    with pytest.raises(ValueError, match="operational_delivery_timestamp_timezone_missing"):
        _instant(merged["date"])


def test_missing_original_creation_is_not_replaced_by_update_or_delivery_time():
    previous = source(status="delivering", updated_at="2026-11-20T10:00:00Z")
    incoming = source(status="delivered", updated_at="2026-12-08T10:00:00Z",
                      delivered_at="2026-12-08T09:00:00Z")
    merged = _merge_salla_raw_snapshot(previous, incoming)
    with pytest.raises(ValueError, match="operational_delivery_timestamp_missing"):
        created_after_start_delivery(merged, START, END)
