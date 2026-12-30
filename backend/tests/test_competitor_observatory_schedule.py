import pytest

from competitor_observatory.schedule import due_slot, next_slot, previous_day_slot, schedule_settings

CONFIG = {"timezone": "Asia/Riyadh", "schedule_times": ["15:00", "23:00"]}


def test_schedule_is_disabled_without_private_settings():
    assert schedule_settings({}) == {"timezone": "Asia/Riyadh", "times": [], "enabled": False}
    assert due_slot({}, "2026-12-30T23:00:00+03:00") is None
    assert next_slot({}, "2026-12-30T23:00:00+03:00") is None


@pytest.mark.parametrize("now,expected", [
    ("2026-12-30T14:59:59+03:00", None),
    ("2026-12-30T12:00:00+00:00", "2026-12-30T15:00:00+03:00"),
    ("2026-12-30T22:59:59+03:00", "2026-12-30T15:00:00+03:00"),
    ("2026-12-30T20:00:00+00:00", "2026-12-30T23:00:00+03:00"),
    ("2026-12-31T00:01:00+03:00", None),
])
def test_exact_riyadh_daily_boundaries(now, expected):
    assert due_slot(CONFIG, now) == expected


def test_next_slot_and_same_slot_yesterday():
    assert next_slot(CONFIG, "2026-12-30T15:00:00+03:00") == "2026-12-30T23:00:00+03:00"
    assert next_slot(CONFIG, "2026-12-30T23:00:00+03:00") == "2026-12-31T15:00:00+03:00"
    assert previous_day_slot("2026-12-30T23:00:00+03:00") == "2026-12-29T23:00:00+03:00"


@pytest.mark.parametrize("config", [
    {"timezone": "UTC", "schedule_times": ["15:00"]},
    {"schedule_times": ["15:00", "15:00"]},
    {"schedule_times": ["15:00", "16:00", "23:00"]},
    {"schedule_times": ["24:00"]},
    {"schedule_times": "15:00"},
])
def test_invalid_private_schedule_fails_closed(config):
    with pytest.raises(ValueError):
        schedule_settings(config)
