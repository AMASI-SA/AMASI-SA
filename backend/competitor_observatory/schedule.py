"""Private, explicit Riyadh capture slots; no scheduler runs at import time."""
from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from .comparison import parse_time

RIYADH = ZoneInfo("Asia/Riyadh")


def schedule_settings(config):
    config = config or {}
    if config.get("timezone", "Asia/Riyadh") != "Asia/Riyadh":
        raise ValueError("schedule_timezone_must_be_riyadh")
    times = config.get("schedule_times", [])
    if not isinstance(times, list) or len(times) > 2:
        raise ValueError("invalid_schedule_times")
    parsed = []
    for value in times:
        if not isinstance(value, str) or len(value) != 5:
            raise ValueError("invalid_schedule_time")
        clock = time.fromisoformat(value)
        if clock.second or clock.microsecond or clock.tzinfo is not None:
            raise ValueError("invalid_schedule_time")
        parsed.append(clock.strftime("%H:%M"))
    if len(parsed) != len(set(parsed)):
        raise ValueError("duplicate_schedule_time")
    return {"timezone": "Asia/Riyadh", "times": sorted(parsed), "enabled": bool(parsed)}


def due_slot(config, now):
    """Latest due slot on the current Riyadh date, including late worker restart.

    The durable Mongo run key makes repeated ticks harmless. Missed prior days
    remain visible gaps: no synthetic backfill is presented as captured history.
    """
    local = parse_time(now).astimezone(RIYADH)
    settings = schedule_settings(config)
    slots = []
    for value in settings["times"]:
        scheduled = datetime.combine(local.date(), time.fromisoformat(value), RIYADH)
        if scheduled <= local:
            slots.append(scheduled)
    return max(slots).isoformat() if slots else None


def previous_day_slot(slot):
    return (parse_time(slot).astimezone(RIYADH) - timedelta(days=1)).isoformat()


def next_slot(config, now):
    local = parse_time(now).astimezone(RIYADH)
    candidates = [datetime.combine(local.date() + timedelta(days=day), time.fromisoformat(value), RIYADH)
                  for day in (0, 1) for value in schedule_settings(config)["times"]]
    future = [candidate for candidate in candidates if candidate > local]
    return min(future).isoformat() if future else None
